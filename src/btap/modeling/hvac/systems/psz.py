"""Packaged single-zone rooftop unit: one shared constant-volume air handler with DX
cooling + a heating coil, tracking ONE control zone's thermostat, delivering to all
served zones through uncontrolled diffusers, with per-zone baseboards.

This is the unified port of NECB sys3 (packaged rooftop) and sys4 (make-up air unit
with exhaust) — topologically identical (the legacy code's own comment: "This is the
same as system type 3... SHOULD WE COMBINE sys3 and sys4"); they differ only in
catalog config (sys_abbr and descriptive name).

The control zone is an explicit caller choice (default: first zone) — no sizing run
or stored loads are needed to elect it.
"""

from __future__ import annotations

import openstudio

from btap.modeling.hvac import equipment_class, naming
from btap.modeling.hvac.components import coils, schedules
from btap.modeling.hvac.systems import baseboards
from btap.modeling.hvac.systems.base_system import BaseSystem


class PSZ(BaseSystem):
    def build(self, model, zones, *, control_zone, namer='default',
              hw_loop=None, chw_loop=None):
        """
        :param model: openstudio.model.Model
        :param zones: list of openstudio.model.ThermalZone
        :param control_zone: openstudio.model.ThermalZone driving the shared handler
        :param namer: 'default' or 'necb_pipe_name'
        :param hw_loop: openstudio.model.PlantLoop or None, for hot-water coil/baseboards
        :param chw_loop: unused (DX cooling); shared contract
        :return: list of openstudio.model.AirLoopHVAC

        Config 'per_zone': true builds ONE packaged unit PER ZONE (each zone its own
        control zone). The shared alternative puts one unit over the whole zone list,
        controlled by ``control_zone``.

        THE SHARED FORM IS NOT THE NECB CONVENTION, which this docstring used to
        claim. A reference System 3 or 4 is "Single-zone" in Table 8.4.x.7.-B, and
        Division A defines a single-zone secondary system as one serving only ONE
        thermal block, so a NECB reference takes the per-zone path — see D-101. The
        shared form came from the pinned gem's `new_auto_zoner: true` default, which
        is an implementation choice and not a reading of the Code; the same library
        builds one unit per zone on its own 90.1 Appendix G path. It remains
        available for a genuinely multiple-zone non-NECB system; it must not be
        described as what NECB expects.
        """
        if self.config.get('per_zone'):
            return [self._build_unit(model, [zone], zone, namer=namer, hw_loop=hw_loop)
                    for zone in zones]

        return [self._build_unit(model, zones, control_zone, namer=namer, hw_loop=hw_loop)]

    def _build_unit(self, model, zones, control_zone, *, namer, hw_loop):
        config = self.config
        sizing = self.sizing
        always_on = model.alwaysOnDiscreteSchedule()
        # The reference-ASHP marker is `heat_source: 'ashp'`. The legacy spelling —
        # `heating_coil_type: 'DX'`, which meant "this is a reference ASHP build"
        # rather than naming a heating coil — is still ACCEPTED as an alias so
        # out-of-tree configs keep working; internally it normalizes to 'DX' so the
        # build below is byte-for-byte the one the old catalog rows produced.
        # `heating: 'none'` / `cooling: 'none'` build the unit WITHOUT that
        # service, for a caller whose zones must not have it (the codes layer's
        # presence rule). No heating: no heating coil, supplemental coil or
        # baseboard, so a heat-pump row degrades to a cooling-only DX unit. No
        # cooling: no cooling coil, EXCEPT on a heat pump, whose DX heating coil
        # cannot be hosted without its cooling coil; that coil is built
        # always-off, so it delivers and consumes nothing.
        heating_none = str(config.get('heating')) == 'none'
        cooling_none = str(config.get('cooling')) == 'none'
        reference_hp = ((config.get('heat_source') == 'ashp'
                         or config.get('heating_coil_type') == 'DX')
                        and not heating_none)
        heating_coil_type = ('DX' if reference_hp
                             else None if heating_none
                             else config.get('heating_coil_type'))
        baseboard_type = 'None' if heating_none else config.get('baseboard_type')

        # --- air handler ---
        air_loop = openstudio.model.AirLoopHVAC(model)
        self.apply_system_sizing(air_loop)

        fan = openstudio.model.FanConstantVolume(model, always_on)
        fan.setName(f"{config['sys_abbr']} Supply Fan")

        # Coil names are load-bearing for host efficiency dispatch (NECB '_dx'/'_ashp'
        # selectors). 8.4.4.9.(7)/8.4.4.10.(8) staged coils: set ONLY by the NECB
        # reference ruleset (system_definitions config), so catalog defaults, proposed
        # models and CBECS builds keep the bare single-speed topology.
        staged_value = config.get('staged_coils')
        staged = staged_value is not None and staged_value is not False
        if reference_hp:
            if staged:
                clg_coil = coils.dx_cooling_multi_speed(
                    model, always_on, name='CoilCoolingDXMultiSpeed_ashp',
                    performance_profile=self.performance_profile)
                htg_coil = coils.dx_heating_multi_speed(
                    model, always_on, name='CoilHeatingDXMultiSpeed_ashp',
                    performance_profile=self.performance_profile)
            else:
                clg_coil = coils.dx_cooling_single_speed(
                    model, always_on, name='CoilCoolingDXSingleSpeed_ashp',
                    performance_profile=self.performance_profile)
                htg_coil = coils.dx_heating_single_speed(
                    model, always_on, name='CoilHeatingDXSingleSpeed_ashp',
                    performance_profile=self.performance_profile)
            supp_coil = coils.heating_coil(model, config.get('supp_htg_fuel', 'Electric'),
                                           always_on, hw_loop=hw_loop,
                                           performance_profile=self.performance_profile)
            if cooling_none:
                clg_coil.setAvailabilitySchedule(schedules.always_off(model))
        elif staged:
            clg_coil = None if cooling_none else coils.dx_cooling_multi_speed(
                model, always_on,
                performance_profile=self.performance_profile)
            # D-49: electric resistance is not a furnace — 8.4.4.9.(7) staging does
            # not reach it, so an electric-heat staged PSZ pairs the multispeed DX
            # cooling coil with a plain single-stage electric coil.
            if heating_none:
                htg_coil = None
            elif heating_coil_type in ('Gas', 'NaturalGas'):
                htg_coil = coils.gas_heating_multi_stage(model, always_on)
            else:
                htg_coil = coils.heating_coil(model, heating_coil_type, always_on,
                                              hw_loop=hw_loop,
                                              performance_profile=self.performance_profile)
            supp_coil = None
        else:
            clg_coil = None if cooling_none else coils.dx_cooling_single_speed(
                model, always_on,
                performance_profile=self.performance_profile)
            htg_coil = None if heating_none else coils.heating_coil(
                model, heating_coil_type, always_on, hw_loop=hw_loop,
                performance_profile=self.performance_profile)
            supp_coil = None

        oa_system = self.build_oa_system(model)

        supply_inlet_node = air_loop.supplyInletNode()
        if staged:
            # Multispeed coils cannot sit bare on an air loop (addToNode returns
            # false) — an AirLoopHVACUnitarySystem container is mandatory.
            # The supplemental coil goes on the LOOP, downstream of the unitary
            # (added first, so the unitary lands upstream of it), NOT in the
            # unitary's supplemental slot: EnergyPlus sizes a unitary's
            # supplemental heater to the heat-pump capacity, which measured 26-70%
            # short of the loop-sized coil and failed the cold-week conditioning
            # gate below the -10 degC compressor cutoff. On the loop it sizes on
            # the loop's heating design and is driven by the outlet
            # SetpointManagerSingleZoneReheat — the legacy arrangement.
            if supp_coil is not None:
                supp_coil.addToNode(supply_inlet_node)
            self._add_staged_unitary(model, air_loop, control_zone, fan,
                                     clg_coil, htg_coil, always_on)
        else:
            # Legacy insertion order at the supply inlet: fan, (supp), htg, clg, oa ->
            # airflow OA -> clg -> htg -> (supp) -> fan.
            fan.addToNode(supply_inlet_node)
            if supp_coil is not None:
                supp_coil.addToNode(supply_inlet_node)
            if htg_coil is not None:
                htg_coil.addToNode(supply_inlet_node)
            if clg_coil is not None:
                clg_coil.addToNode(supply_inlet_node)
        # #217: attach through BaseSystem so energy recovery reaches
        # the OA nodes, which only exist once attached.
        self.attach_oa_system(model, oa_system, supply_inlet_node)
        if config.get('all_outdoor_air'):
            # #259: a 100%-outdoor-air unit in OPERATION, not merely sized as one.
            self.run_on_full_outdoor_air(model, air_loop, oa_system)

        # PSZ is "packaged single zone": the catalogue row names factory-made
        # unitary equipment, so the model SAYS so rather than leaving a reader
        # to infer it from a bare DX coil on a CV loop — which describes a
        # field-erected built-up system just as well. Declared on the loop, it
        # survives the OSM round trip, forward-translates to nothing, and is
        # readable by any consumer including one that never saw this catalogue.
        # Part 5's Table 5.2.12.1.-A puts packaged AND matched split equipment
        # under "air-cooled unitary", which is what a PSZ with a DX coil is —
        # EXCEPT on the reference-ASHP branch, where the row names a heat pump
        # and the declaration should say the most specific thing it knows.
        #
        # This produces no different NECB result today: topology positively
        # establishes the heat pump (`heat_pump=True`, sources `['air']`),
        # `_is_heat_pump` sees it, and Article 8.4.4.13's redirect precedes any
        # Table 8.4.4.7.-A identity use, where `heat_pump` is on the Code's
        # list anyway. It is corrected because the vocabulary is PUBLIC and
        # single-valued: a consumer treating the declaration as exhaustive
        # would read these eight rows as unitary air conditioners, and Part 5
        # treats heat pumps distinctly (#154; Sol, `335` item 1).
        equipment_class.declare(
            air_loop, 'heat_pump' if reference_hp else 'air_cooled_unitary')

        # Single-zone reheat setpoint manager tracking the control zone.
        spm = openstudio.model.SetpointManagerSingleZoneReheat(model)
        spm.setControlZone(control_zone)
        if sizing.get('setpoint_manager_single_zone_reheat_supply_temp_min') is not None:
            spm.setMinimumSupplyAirTemperature(
                sizing['setpoint_manager_single_zone_reheat_supply_temp_min'])
        if sizing.get('setpoint_manager_single_zone_reheat_supply_temp_max') is not None:
            spm.setMaximumSupplyAirTemperature(
                sizing['setpoint_manager_single_zone_reheat_supply_temp_max'])
        spm.addToNode(air_loop.supplyOutletNode())

        # --- zones: sizing, baseboards, diffusers ---
        for zone in zones:
            self.apply_zone_sizing(zone)
            baseboard = baseboards.add(model, zone, baseboard_type, hw_loop=hw_loop)
            diffuser = openstudio.model.AirTerminalSingleDuctUncontrolled(model, always_on)
            air_loop.addBranchForZone(zone, diffuser.to_StraightComponent())
            if baseboard is not None and len(zones) == 1 and not reference_hp:
                # D-111: the unit's terminal first, the baseboard trims — in
                # EXACTLY D-91's scope, where the NECB reference already orders
                # its System 3/4 zones this way, so no reference result moves.
                # D-91 keeps two cases OUT as separate items, and so does this:
                # a SHARED unit (DF-8, a D-28 question) and the HEAT-PUMP
                # reference (DF-9: its loop gas coil is beyond dispatch and its
                # heat pump is starved). Reordering those changed a heat-pump
                # reference's result in determination-04, which the freezer's
                # pinned AHJ-14 and capacity-iteration assertions caught.
                self.terminal_first(zone, diffuser, baseboard)
        # No reheat terminal: the central coil is these zones' air-side heat.
        self.match_central_heating_to_zones(air_loop, zones)

        htg_part = 'none' if heating_none else heating_coil_type
        clg_part = 'none' if cooling_none else 'dx'
        if reference_hp:
            clg_part = 'ashp'
            supp = self.config.get('supp_htg_fuel', 'Electric')
            if supp in ('Gas', 'NaturalGas'):
                htg_part = 'ashp>c-g'
            elif supp in ('Hot Water', 'HotWater'):
                htg_part = 'ashp>c-hw'
            else:
                htg_part = 'ashp>c-e'
        naming.apply(namer, air_loop,
                     system_name=config['id'],
                     sys_abbr=config['sys_abbr'],
                     sys_oa='mixed',
                     parts={
                         'sys_hr': 'none',
                         'sys_clg': clg_part,
                         'sys_htg': htg_part,
                         'sys_sf': 'cv',
                         'zone_htg': baseboard_type,
                         'zone_clg': 'none',
                         'sys_rf': 'none',
                     },
                     suffix=control_zone.nameString())
        return air_loop

    def _add_staged_unitary(self, model, air_loop, control_zone, fan, clg_coil,
                            htg_coil, always_on):
        """Wrap the fan and staged coils in an AirLoopHVACUnitarySystem — the only
        SDK container that can host multispeed coils on an air loop.

        Control mirrors the legacy multi-speed sys3 build: Load control tracking
        the elected control zone, an always-on fan schedule, and the
        SetpointManagerSingleZoneReheat left on the loop outlet. Capacities and
        flows are AUTOSIZED throughout; the equal capacity increments the code
        asks for are realized by the UnitarySystemPerformanceMultispeed flow
        ratios (stage k -> k/N), NOT by hard-setting stage capacities.

        :return: openstudio.model.AirLoopHVACUnitarySystem
        """
        unitary = openstudio.model.AirLoopHVACUnitarySystem(model)
        unitary.setName(
            f"{self.config['sys_abbr']} Staged Unitary {control_zone.nameString()}")
        unitary.setControlType('Load')
        unitary.setControllingZoneorThermostatLocation(control_zone)
        unitary.setSupplyFan(fan)
        unitary.setFanPlacement('BlowThrough')
        # The unitary's OWN availability schedule gates the fan inside it — the
        # air loop's availability does not reach it, and left at the always-on
        # default the reference fan runs 8760 h whatever 8.4.3.2.(1) says the
        # system's hours are. It follows the loop's schedule (the D-14 pass
        # re-points it at the schedule inherited from the proposed).
        # The fan OPERATING MODE stays continuous — a constant-volume system
        # runs its fan whenever it is available, and EnergyPlus rejects a mode
        # schedule containing zeros for this field anyway (it must be blank for
        # cycling, or strictly positive).
        unitary.setAvailabilitySchedule(air_loop.availabilitySchedule())
        unitary.setSupplyAirFanOperatingModeSchedule(always_on)
        if clg_coil is not None:
            unitary.setCoolingCoil(clg_coil)
        if htg_coil is not None:
            unitary.setHeatingCoil(htg_coil)
        if self.sizing.get('setpoint_manager_single_zone_reheat_supply_temp_max') is not None:
            unitary.setMaximumSupplyAirTemperature(
                self.sizing['setpoint_manager_single_zone_reheat_supply_temp_max'])
        performance = openstudio.model.UnitarySystemPerformanceMultispeed(model)
        performance.setName(
            f"{self.config['sys_abbr']} Multispeed Performance {control_zone.nameString()}")
        unitary.setDesignSpecificationMultispeedObject(performance)
        coils.set_stage_flow_ratios(unitary)
        unitary.addToNode(air_loop.supplyInletNode())
        return unitary
