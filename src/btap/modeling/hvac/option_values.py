"""The VALUES each `build_system` config option accepts, declared once (#320).

#224 refused a config KEY no builder reads; the values stayed unchecked. A
builder compares an option to the values it knows and builds its default for
anything else, so `heat_rejection: 'made_up'` built a fluid cooler,
`per_zone: 'maybe'` (truthy) built one unit per zone, `heating: False` on a
psz built heating (only the string 'none' turns it off) and
`supp_htg_fuel: 'Propane'` on an air-source heat pump built an electric coil.

Each option is declared here ONCE: `OPTION_VALUES` for the meaning the option
has in every family that reads it, `FAMILY_OPTION_VALUES` where one family
reads the same key differently (`heating` is a boolean on a furnace and the
switch 'none' elsewhere). Where a module already names its vocabulary — the
plant sources, the ERV fields, `equipment_class.VALUES` — that constant is
used rather than restated.

`validate` runs in `builder._preflight_resolved` on the FULLY MERGED config
(the row's own defaults, alias config and the caller's overrides), for the
keys that family reads, so it runs before any teardown.
`tests/modeling/test_composite_config.py` fails if a key a family reads has
no declaration here.
"""

from __future__ import annotations

import math
from types import MappingProxyType

from btap.modeling.hvac import energy_recovery, equipment_class
from btap.modeling.hvac.components.coils import HEATING_COIL_TYPES
from btap.modeling.hvac.components.ecm_air import TERMINAL_BACKUP_TYPES
from btap.modeling.hvac.systems import plant_loops
from btap.modeling.hvac.systems.baseboards import BASEBOARD_TYPES
from btap.modeling.hvac.systems.dual_duct import _DIRECT_HEAT, _HYDRONIC_HEAT
from btap.modeling.hvac.systems.vav_reheat import VAVReheat


class OneOf:
    """Exactly one of `values`, compared by type as well as value, so `True`
    is not taken for `1` and `1.0` is not taken for `True`."""

    def __init__(self, *values):
        self.values = values

    def accepts(self, value):
        return any(type(value) is type(allowed) and value == allowed
                   for allowed in self.values)

    def __str__(self):
        return f'one of {list(self.values)!r}'


class Number:
    """A finite real number (not a boolean) within optional bounds."""

    def __init__(self, minimum=None, maximum=None):
        self.minimum, self.maximum = minimum, maximum

    def accepts(self, value):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        if not math.isfinite(value):
            return False
        return ((self.minimum is None or value >= self.minimum)
                and (self.maximum is None or value <= self.maximum))

    def __str__(self):
        bounds = []
        if self.minimum is not None:
            bounds.append(f'>= {self.minimum}')
        if self.maximum is not None:
            bounds.append(f'<= {self.maximum}')
        return 'a finite number' + (f" {' and '.join(bounds)}" if bounds else '')


class Text:
    """A non-empty string (a name the builder writes into the model)."""

    def accepts(self, value):
        return isinstance(value, str) and bool(value.strip())

    def __str__(self):
        return 'a non-empty string'


class Mapping:
    """A dict whose contents the reading builder checks itself, or None."""

    def accepts(self, value):
        return value is None or isinstance(value, dict)

    def __str__(self):
        return 'a mapping (dict) or None'


class Either:
    """Any one of several declarations."""

    def __init__(self, *specs):
        self.specs = specs

    def accepts(self, value):
        return any(spec.accepts(value) for spec in self.specs)

    def __str__(self):
        return ' or '.join(map(str, self.specs))


class ErvProfile:
    """A profile name `energy_recovery.profiles()` carries."""

    def accepts(self, value):
        return isinstance(value, str) and value in energy_recovery.profiles()

    def __str__(self):
        return f'one of {sorted(energy_recovery.profiles())!r}'


BOOL = OneOf(True, False)
#: The switch the psz, VAV, fan-coil and MAU/PTAC builders test with
#: `str(value) == 'none'`; nothing else turns the service off, so `False`
#: would build it.
NONE_SWITCH = OneOf('none')
_NONE = ('None', None)
#: An air-loop or terminal heating coil, by `coils.heating_coil` keyword.
HEATING_COIL = OneOf(*HEATING_COIL_TYPES)
#: A heating coil, or 'None' for no coil.
HEATING_COIL_OR_NONE = OneOf(*HEATING_COIL_TYPES, *_NONE)

OPTION_VALUES = MappingProxyType({
    # plant flags and plant identity (#224 checks these too, in
    # `plant_loops.validate_plant_config`; they are declared here so every
    # option has one place that says what it takes)
    'needs_boiler': BOOL,
    'needs_chiller': BOOL,
    'boiler_fuel': OneOf(*plant_loops.BOILER_FUELS),
    'hw_source': OneOf(*sorted(plant_loops.HOT_WATER_SOURCES)),
    'hw_supply': OneOf(*plant_loops.HOT_WATER_SUPPLY_MODES),
    'hw_controls': Mapping(),
    'hot_water_profile': Mapping(),
    # A label the codes layer stamps on the boilers and later matches; the
    # modeling layer is code-neutral, so it names no classes of its own.
    'boiler_part_load_curve_class': Either(Text(), OneOf(None)),
    # D-120: a boiler plant's kind; None is the conventional plant.
    'boiler_type': Either(OneOf(*plant_loops.BOILER_TYPES), OneOf(None)),
    'chiller_type': OneOf('Scroll', 'Centrifugal', 'Rotary Screw', 'Reciprocating'),
    'chw_source': OneOf(*sorted(plant_loops.CHILLED_WATER_SOURCES)),
    'chilled_water_profile': Mapping(),
    # energy recovery, central and zonal
    'needs_erv': BOOL,
    'needs_zone_erv': BOOL,
    'erv_profile': ErvProfile(),
    'erv_heat_exchanger_type': OneOf(*energy_recovery.ERV_TYPES),
    'erv_frost_control_type': OneOf(*energy_recovery.ERV_FROST_CONTROLS),
    'erv_bypass_control_type': OneOf(*energy_recovery.ERV_BYPASS_CONTROLS),
    **{key: BOOL for key in energy_recovery.ERV_BOOLEAN_FIELDS},
    **{key: Number(*bounds) for key, bounds in energy_recovery.ERV_NUMBER_BOUNDS.items()},
    # shared by several families with one meaning
    'sizing': Mapping(),
    'sys_abbr': Text(),
    'baseboard_type': OneOf(*BASEBOARD_TYPES),
    'heating': NONE_SWITCH,
    'cooling': NONE_SWITCH,
    'per_zone': BOOL,
    'terminal_first': BOOL,
    'all_outdoor_air': BOOL,
    'ventilation': BOOL,
    'heating_coil_type': HEATING_COIL,
    'mau_heating_coil_type': HEATING_COIL_OR_NONE,
    'supp_htg_fuel': HEATING_COIL,
    'cooling_type': OneOf('chilled_water', 'dx'),
    # one family each
    'heat_source': OneOf('ashp'),
    'staged_coils': BOOL,
    'reference_hp': BOOL,
    'ptac_heating_type': OneOf(*HEATING_COIL_TYPES, None),
    'reheat': OneOf(*HEATING_COIL_TYPES, None),
    'equipment_class': OneOf(*equipment_class.VALUES),
    'fan_coil_type': OneOf('FPFC', 'TPFC'),
    'mau': BOOL,
    'mau_cooling_type': OneOf('DX', 'Hydronic', 'Hot Water', 'HotWater', 'Chilled Water'),
    'terminal_type': OneOf(*VAVReheat.TERMINAL_TYPES),
    'unit_type': OneOf('ptac', 'pthp', 'window_ac'),
    'heat_rejection': OneOf('fluid_cooler', 'cooling_tower', 'ground'),
    'zone_ventilation': BOOL,
    'terminal_backup': OneOf(*TERMINAL_BACKUP_TYPES),
    'vent_type': OneOf('doas', 'mixed'),
    'plant_type': OneOf('cawhp', 'gshp'),
    'ground_loop_minimum_temperature': Number(),
    'ground_loop_maximum_temperature': Number(),
    'beam_type': OneOf('Active', 'Passive'),
    'beam_design_inlet_water_temperature': Number(),
    'beam_design_outlet_water_temperature': Number(),
    'dewpoint_margin': Number(),
    'doas_supply_air_temperature': Number(),
    'doas_maximum_humidity_ratio': Number(),
    'crah_supply_air_temperature': Number(),
    'crah_maximum_humidity_ratio': Number(),
})

#: Where a family reads a key with a meaning of its own.
FAMILY_OPTION_VALUES = MappingProxyType({
    'furnace': {'heating': BOOL, 'cooling': BOOL, 'heating_type': HEATING_COIL},
    'doas': {'cooling': BOOL, 'heating_type': HEATING_COIL_OR_NONE},
    'dual_duct': {'heating_type': OneOf(*_HYDRONIC_HEAT, *_DIRECT_HEAT)},
    'unit_heaters': {'heating_type': HEATING_COIL},
    'zone_terminal': {'heating_type': OneOf('Electric', 'Electricity', 'Water',
                                            'Hot Water', *_NONE)},
    'crah': {'cooling_type': OneOf('Hydronic')},
    # anything but 'Gas' built an electric coil
    'ecm_ashp_baseboard': {'air_eqpt': OneOf('ashp', 'ccashp'),
                           'supp_htg_fuel': OneOf('Electric', 'Gas')},
    'ecm_doas_vrf': {'air_eqpt': OneOf('ashp', 'ccashp'),
                     'supp_htg_fuel': OneOf('Electric', 'Gas')},
    # anything but 'ashp' built hydronic coils; anything but 'None' or 'Gas'
    # an electric supplemental coil
    'ecm_hp_fancoils': {'air_eqpt': OneOf('hydronic', 'ashp'),
                        'supp_htg_fuel': OneOf('None', 'Gas', 'Electric')},
})


def spec_for(family, key):
    """The declaration `family` reads `key` under, or None if there is none."""
    return FAMILY_OPTION_VALUES.get(family, {}).get(key, OPTION_VALUES.get(key))


def validate(row_id, family, config, keys):
    """Refuse any of `keys` present in `config` whose value its declaration
    does not accept, naming what it does accept."""
    for key in sorted(k for k in keys if k in config):
        spec = spec_for(family, key)
        if spec is None:
            raise ValueError(f"no value declaration for {family} option '{key}'")
        if not spec.accepts(config[key]):
            raise ValueError(
                f"'{row_id}' ({family}): {key}={config[key]!r} is not accepted; "
                f'{key} must be {spec}')
