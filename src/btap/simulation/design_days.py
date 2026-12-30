"""Diagnose design days that size a building on implausible inputs (#434).

DISCLOSURE only: every finding is an audit WARNING. Nothing here refuses a
run, and nothing repairs the caller's weather or schedules — BTAP does not
invent a design condition (#392). Two defects are recognised, each chosen so
that a normal model and every shipped DDY stay silent:

1. A cooling design day whose sky model yields NO SOLAR: an ASHRAE tau sky
   (``ASHRAETau``/``ASHRAETau2017``) with the beam or the diffuse optical
   depth at 0, or an ``ASHRAEClearSky`` day with clearness 0. EnergyPlus's
   ``ASHRAETauModel`` sets beam, diffuse and global irradiance to zero when
   EITHER tau is <= 0 (WeatherManager.cc, 25.2.0), so one zero is enough.
   The ``WinterDesignDay`` entries of a DDY carry clearness 0 on purpose,
   which is why only cooling days are examined.
2. A load or cooling-setpoint ``ScheduleRuleset`` whose SUMMER DESIGN-DAY
   profile is not what an ordinary day at the design date runs — only
   checked when a ``SummerDesignDay`` cooling day is attached, because only
   that day type reads the profile:

   - a DEFAULTED summer profile (the ruleset falls back to its default day)
     where a rule covers a cooling design date and the default day's peak is
     under half the peak of those rules — the default day is a weekend or
     off profile, so cooling sizes against an unoccupied building;
   - an EXPLICIT summer profile that is all zero on a load schedule that is
     non-zero on its ordinary days (the "empty" profile #392 found);
   - a DEFAULTED cooling-setpoint profile whose lowest setpoint is more than
     1 K above the lowest setpoint of the rules covering a cooling design
     date — the design day runs at the setup temperature all day.

   A ruleset with no rule covering the design dates is never flagged: its
   default day IS the ordinary profile, so falling back to it is correct.
"""

from __future__ import annotations

from btap._compat import opt

_TAU_MODELS = ("ASHRAETau", "ASHRAETau2017")
_DEFAULT_PEAK_RATIO = 0.5
_SETUP_DELTA_K = 1.0


def _is_cooling_day(dd) -> bool:
    if dd.dayType() == "SummerDesignDay":
        return True
    name = dd.nameString().lower()
    return " clg " in f" {name} " or "cooling" in name


def _zero_solar(dd):
    model = dd.solarModelIndicator()
    if model in _TAU_MODELS:
        taub = dd.ashraeClearSkyOpticalDepthForBeamIrradiance()
        taud = dd.ashraeClearSkyOpticalDepthForDiffuseIrradiance()
        if taub <= 0.0 or taud <= 0.0:
            return {"solar_model_indicator": model, "tau_beam": taub,
                    "tau_diffuse": taud, "day_type": dd.dayType()}
    elif model == "ASHRAEClearSky" and dd.skyClearness() <= 0.0:
        return {"solar_model_indicator": model,
                "sky_clearness": dd.skyClearness(), "day_type": dd.dayType()}
    return None


def _month_day(date):
    return date.monthOfYear().value(), date.dayOfMonth()


def _rule_covers(rule, dates) -> bool:
    if rule.dateSpecificationType() == "SpecificDates":
        specific = {_month_day(d) for d in rule.specificDates()}
        return any(md in specific for md in dates)
    start, end = opt(rule.startDate()), opt(rule.endDate())
    if start is None or end is None:
        return True
    s, e = _month_day(start), _month_day(end)
    if s <= e:
        return any(s <= md <= e for md in dates)
    return any(md >= s or md <= e for md in dates)  # wraps the year end


def _schedule_uses(model):
    """{schedule handle: (ScheduleRuleset, kind, sorted user names)} for the
    fractional loads and the cooling setpoints a sizing run reads."""
    uses = {}

    def add(schedule, kind, user):
        ruleset = opt(schedule.to_ScheduleRuleset()) if schedule else None
        if ruleset is None:
            return
        entry = uses.setdefault((str(ruleset.handle()), kind),
                                (ruleset, kind, set()))
        entry[2].add(user)

    for getter, kind, accessor in (
            ("getPeoples", "load", "numberofPeopleSchedule"),
            ("getLightss", "load", "schedule"),
            ("getElectricEquipments", "load", "schedule"),
            ("getGasEquipments", "load", "schedule")):
        for load in getattr(model, getter)():
            add(opt(getattr(load, accessor)()), kind, load.nameString())
    for tstat in model.getThermostatSetpointDualSetpoints():
        add(opt(tstat.coolingSetpointTemperatureSchedule()), "cooling_setpoint",
            tstat.nameString())
    return sorted(((r, k, sorted(u)) for r, k, u in uses.values()),
                  key=lambda t: (t[0].nameString(), t[1]))


def _schedule_finding(ruleset, kind, dates):
    default = list(ruleset.defaultDaySchedule().values())
    covering = [list(r.daySchedule().values()) for r in ruleset.scheduleRules()
                if _rule_covers(r, dates)]
    covering = [v for v in covering if v]
    if not default:
        return None
    if ruleset.isSummerDesignDayScheduleDefaulted():
        if not covering:
            return None
        if kind == "load":
            rules_peak = max(max(v) for v in covering)
            if rules_peak > 0.0 and max(default) < _DEFAULT_PEAK_RATIO * rules_peak:
                return ("defaulted_low_peak",
                        {"summer_design_day_defaulted": True,
                         "default_day_peak": max(default),
                         "covering_rules_peak": rules_peak})
        else:
            rules_low = min(min(v) for v in covering)
            if min(default) > rules_low + _SETUP_DELTA_K:
                return ("defaulted_setup",
                        {"summer_design_day_defaulted": True,
                         "default_day_lowest_setpoint_c": min(default),
                         "covering_rules_lowest_setpoint_c": rules_low})
        return None
    if kind != "load":
        return None
    summer = list(ruleset.summerDesignDaySchedule().values())
    ordinary_peak = max([max(default)] + [max(v) for v in covering])
    if summer and max(summer) == 0.0 and ordinary_peak > 0.0:
        return ("empty_summer_profile",
                {"summer_design_day_defaulted": False,
                 "summer_design_day_peak": 0.0,
                 "ordinary_day_peak": ordinary_peak})
    return None


_SCHEDULE_ACTIONS = {
    "defaulted_low_peak": (
        "schedule has NO SUMMER DESIGN-DAY PROFILE and its default day peaks "
        "under half of the rules in force on the cooling design date — the "
        "cooling design day runs the default (off-hours) profile, so internal "
        "gains and cooling sizing are understated"),
    "defaulted_setup": (
        "cooling setpoint schedule has NO SUMMER DESIGN-DAY PROFILE and its "
        "default day is a SETUP profile — the cooling design day is held "
        "above the occupied setpoint, so cooling sizing is understated"),
    "empty_summer_profile": (
        "schedule's summer design-day profile is ALL ZERO although the "
        "schedule is non-zero on ordinary days — the cooling design day "
        "carries none of this load, so cooling sizing is understated"),
}


def diagnose_design_days(model, audit):
    """Warn (never refuse, never repair) about attached design days that
    size the building on implausible solar or schedule inputs. Returns the
    number of warnings written."""
    if audit is None:
        return 0
    days = sorted(model.getDesignDays(), key=lambda d: d.nameString())
    cooling = [d for d in days if _is_cooling_day(d)]
    count = 0
    for dd in cooling:
        inputs = _zero_solar(dd)
        if inputs is None:
            continue
        audit.warn(
            "climate",
            "cooling design day has ZERO SOLAR — its sky model gives no beam "
            "or diffuse irradiance, so cooling equipment autosizes without "
            "solar gain; BTAP does not repair design-day weather",
            target=dd.nameString(), inputs=inputs)
        count += 1

    dates = sorted({(d.month(), d.dayOfMonth()) for d in cooling
                    if d.dayType() == "SummerDesignDay"})
    if not dates:
        return count
    for ruleset, kind, users in _schedule_uses(model):
        finding = _schedule_finding(ruleset, kind, dates)
        if finding is None:
            continue
        code, inputs = finding
        audit.warn(
            "climate",
            _SCHEDULE_ACTIONS[code] + "; BTAP does not repair the schedule",
            target=ruleset.nameString(),
            inputs={"schedule_role": kind, "used_by": users,
                    "cooling_design_dates": [f"{m:02d}-{d:02d}" for m, d in dates],
                    **inputs})
        count += 1
    return count
