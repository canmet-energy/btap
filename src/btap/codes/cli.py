"""The command-line face of performance_compliance (port of btap-necb's
cli.rb): one .osm in, a verdict + EUIs + a self-contained HTML report out.

All logic lives here rather than in the console-script shim so it is testable
IN-PROCESS against io.StringIO — a subprocess test of a 40-minute pipeline is
not a test anyone runs. ``run`` returns an int and never calls exit; ``main``
(the console script) does that, via ``os._exit`` (Ruby ``exit!``) after
flushing."""

from __future__ import annotations

import argparse
import glob as _glob
import json
import os
import re
import sys
import threading
import time
from datetime import date
from pathlib import Path

from btap._compat import opt, ruby_round, ruby_str
from btap.codes import code_ids, resolve
from btap.codes._thermal_bridging_options import (
    BUILT_IN_PSI_SETS,
    DEFAULT_PSI_SET,
)

#: The code edition a run selects when the caller names none. A literal is
#: deliberate: the default must not move when a NEW edition is registered.
DEFAULT_CODE = "necb2020"


def family_label():
    """The code family name for help text ('NECB'), read off the registered
    editions rather than hardcoded — Stage 9's second family renders itself."""
    return "/".join(sorted({resolve(c).label.split(" ")[0] for c in code_ids()}))

#: Exit codes are load-bearing: "your building fails the code", "your file is
#: not NECB-tagged" and "EnergyPlus crashed" have three different fixes, and a
#: demo audience hits all three. Collapsing them into 1 would be a lie.
EXIT = {
    "compliant": 0,        # 8.4.1.2 satisfied
    "not_compliant": 1,    # a VERDICT, not an error
    "usage": 2,            # bad flag, missing file, unresolvable HDD
    "preflight": 3,        # the model was rejected before any simulation ran
    "simulation": 4,       # EnergyPlus severe/fatal, or no engine
    "internal": 5,         # anything unanticipated
    "no_determination": 6,  # --quick, --simulate sizing|none, or compliant None
}

QUICK_RUN_PERIOD = {"begin_month": 1, "begin_day": 1, "end_month": 1,
                    "end_day": 7}


class _UsageError(Exception):
    """Every parse/validation problem funnels here (Ruby: the OptionParser
    rescue + the validate() string returns)."""


class _Parser(argparse.ArgumentParser):
    """argparse that RAISES instead of exiting — ``run`` owns the exit
    code."""

    def error(self, message):
        raise _UsageError(message)


def run(argv, out=None, err=None):
    """:return: an EXIT code int; never raises, never exits."""
    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr
    o, early = parse(argv, out, err)
    if early is not None:
        return early

    if o.get("ancillary_suggestions"):
        try:
            return _write_ancillary_suggestions(o, out)
        except (OSError, ValueError) as error:
            print(f"ERROR: {error}", file=err)
            return EXIT["usage"]
        except Exception as error:
            print(f"ERROR: {error}", file=err)
            return EXIT["internal"]

    backend_problem = select_backend(o)
    if backend_problem:
        print(f"ERROR: {backend_problem}", file=err)
        return EXIT["usage"]

    ticker = None
    if not (o.get("quiet") or o.get("json")):
        ticker = Progress.start(o["run_dir"], out)
    try:
        from btap.codes.compliance import (
            PreflightError,
            performance_compliance,
        )
        try:
            model, kwargs = compliance_kwargs(o)
            result = performance_compliance(model, **kwargs)
            Progress.stop(ticker)
            emit(result, o, out)
            return verdict_exit(result)
        except PreflightError as e:
            Progress.stop(ticker)
            preflight_help(e, o, err)
            return EXIT["preflight"]
        except ValueError as e:
            Progress.stop(ticker)
            print(f"ERROR: {e}", file=err)
            return EXIT["usage"]
        except Exception as e:
            Progress.stop(ticker)
            # The Local backend already extracts the E+ severe/fatal blocks
            # and names the log; reprint it verbatim rather than paraphrasing
            # it worse.
            message = str(e)
            simulation = "EnergyPlus" in message or "openstudio CLI" in message
            print(f"ERROR: {message}", file=err)
            note = audit_note(o.get("run_dir"))
            if note:
                print(note, file=err)
            return EXIT["simulation"] if simulation else EXIT["internal"]
    finally:
        Progress.stop(ticker)


# ---------------------------------------------------------------- parsing

def parse(argv, out, err):
    """:return: (options, None) or (None, early exit code)"""
    o = {"code": DEFAULT_CODE, "simulate": "annual", "report_html": True,
         "backend": "local", "report_options": {}, "necb_loads": {},
         "ground_model": "kiva", "thermal_bridging": DEFAULT_PSI_SET,
         "ancillary_policy": "auto"}
    parser = build_parser()
    try:
        namespace, rest = parser.parse_known_args(list(argv))
        unknown_flags = [a for a in rest if a.startswith("-")]
        if unknown_flags:
            raise _UsageError(f"invalid option: {' '.join(unknown_flags)}")
    except argparse.ArgumentError as e:
        # exit_on_error=False surfaces bad values (e.g. an unknown --code)
        # as ArgumentError instead of routing them through Parser.error.
        print(f"ERROR: {e}", file=err)
        print(parser.format_help(), file=err)
        return None, EXIT["usage"]
    except _UsageError as e:
        print(f"ERROR: {e}", file=err)
        print(parser.format_help(), file=err)
        return None, EXIT["usage"]

    if namespace.help:
        print(parser.format_help(), file=out)
        return None, EXIT["compliant"]
    if namespace.version:
        version = _version()
        notice = _maturity(version)
        print(f"btap-compliance {version}" + (f" ({notice})" if notice else ""), file=out)
        return None, EXIT["compliant"]

    _collect(o, namespace)
    o["simulate"] = o.get("simulate") or "annual"

    # Informational, like --help: answering "what weather do I have?" must
    # not require a model the user has not chosen yet.
    if o.get("list_cities"):
        print(Weather.catalogue_text(), file=out)
        return None, EXIT["compliant"]

    o["model"] = rest.pop(0) if rest else None
    if not o["model"]:
        print("ERROR: no model given.", file=err)
        print(parser.format_help(), file=err)
        return None, EXIT["usage"]
    if rest:
        print(f"ERROR: unexpected extra argument(s): {' '.join(rest)}",
              file=err)
        return None, EXIT["usage"]

    if o.get("ancillary_suggestions") or o.get("ancillary_template"):
        if not o.get("ancillary_suggestions") or not o.get("ancillary_template"):
            print("ERROR: --suggest-ancillary-spaces and "
                  "--ancillary-spaces-template must be used together",
                  file=err)
            return None, EXIT["usage"]
        if namespace.simulate not in (None, "none"):
            print("ERROR: suggestion mode does not run compliance; use "
                  "--simulate none or omit --simulate", file=err)
            return None, EXIT["usage"]
        if o.get("backend") != "local":
            print("ERROR: suggestion mode is local-only; --backend remote "
                  "is not supported", file=err)
            return None, EXIT["usage"]
        unused = {
            "epw": "--epw", "ddy": "--ddy", "hdd": "--hdd", "city": "--city",
            "quick": "--quick", "space_type": "--space-type",
            "space_type_map": "--space-type-map",
            "space_type_vintage": "--space-type-vintage",
            "space_type_overrides": "--space-type-overrides", "costs_csv":
                "--costs-csv",
        }
        ignored = [flag for key, flag in unused.items() if o.get(key)]
        if ignored or o.get("necb_loads"):
            flags = ignored + (["--shw-fuel/--hvac-system"]
                               if o.get("necb_loads") else [])
            print("ERROR: suggestion mode reads the model as tagged and does "
                  "not apply " + ", ".join(flags), file=err)
            return None, EXIT["usage"]
        o["simulate"] = "none"
        problem = validate(o)
        if not problem:
            output_paths = [o["ancillary_suggestions"],
                            o["ancillary_template"]]
            input_paths = [o["model"]]
            if o.get("ancillary_spaces"):
                input_paths.append(o["ancillary_spaces"])
            normalized_outputs = [os.path.realpath(path)
                                  for path in output_paths]
            if len(set(normalized_outputs)) != len(normalized_outputs):
                problem = "suggestion report and declaration template must use different paths"
            elif set(normalized_outputs) & {
                    os.path.realpath(path) for path in input_paths}:
                problem = "suggestion outputs must not overwrite the model or input declarations"
            else:
                for path in output_paths:
                    parent = os.path.dirname(os.path.abspath(path))
                    if not os.path.isdir(parent):
                        problem = f"suggestion output directory not found: {parent}"
                        break
    else:
        problem = Weather.resolve(o) or validate(o)
    if problem:
        print(f"ERROR: {problem}", file=err)
        return None, EXIT["usage"]
    if not o.get("run_dir"):
        stem = Path(o["model"]).stem
        o["run_dir"] = os.path.join(os.getcwd(), f"necb_run_{stem}")
    return o, None


def build_parser():
    p = _Parser(
        prog="btap-compliance", add_help=False, exit_on_error=False,
        usage="btap-compliance MODEL.osm --epw FILE [options]",
        description=(f"{family_label()} Part 8 performance-path compliance: runs the "
                     "proposed and reference\nbuildings and reports the "
                     "8.4.1.2 determination."),
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--epw", metavar="PATH",
                   help="weather file (required unless --simulate none)")
    p.add_argument("--ddy", metavar="PATH",
                   help="design-day file (default: the .ddy beside --epw)")
    p.add_argument("--hdd", type=float, metavar="N",
                   help="heating degree-days (default: from the EPW site)")
    p.add_argument("--city", metavar="NAME",
                   help="bundled/cached city instead of --epw "
                        "(--list-cities to see them)")
    p.add_argument("--list-cities", action="store_true",
                   help="list the weather files this install carries")
    p.add_argument("-o", "--out", dest="run_dir", metavar="DIR",
                   help="run directory (default: ./necb_run_<model>)")
    p.add_argument("--code", choices=code_ids(), default=DEFAULT_CODE,
                   help=f"code edition: {' or '.join(code_ids())} "
                        f"(default {DEFAULT_CODE})")
    p.add_argument("--storeys", type=int, metavar="N",
                   help="above-ground storey count override")
    p.add_argument("--refrigerated-zones", metavar="NAME[,NAME...]",
                   help="thermal zones that are refrigerated space; the model "
                        "cannot express this, and Table 8.4.x.7.-A selects "
                        "System 5 for them")
    p.add_argument("--kitchen-hood-zones", metavar="NAME[,NAME...]",
                   help="thermal zones containing food preparation with a "
                        "kitchen hood or vented appliance")
    p.add_argument("--space-type-vintage", choices=["NECB2011"],
                   help="force translation of NECB2011 space-type tags to "
                        "the selected edition")
    p.add_argument("--space-type-overrides", metavar="FILE",
                   help='JSON {"overrides":[{"source":[building,space],'
                        '"destination":[building,space]}]} for ambiguous or '
                        "unlisted legacy space types")
    p.add_argument("--ancillary-spaces", metavar="FILE",
                   help='JSON {"ancillary space": "host space"}: small spaces '
                        "that serve larger spaces of another type and take "
                        "their reference HVAC system (Table 8.4.x.7.-A "
                        "Note (2)); each is checked against the model")
    p.add_argument("--ancillary-policy", choices=("auto", "strict"),
                   default="auto",
                   help="ancillary-space handling: auto accepts only "
                        "unambiguous, model-valid suggestions as explicitly "
                        "warned assumptions (default); strict leaves "
                        "suggestions inactive and requires review before "
                        "sizing when selection remains unresolved")
    p.add_argument("--suggest-ancillary-spaces", dest="ancillary_suggestions",
                   metavar="REPORT",
                   help="write a local, unconfirmed candidate report; requires "
                        "--ancillary-spaces-template and does not simulate")
    p.add_argument("--ancillary-spaces-template", dest="ancillary_template",
                   metavar="FILE",
                   help="write confirmed declarations only in the existing "
                        "--ancillary-spaces JSON format")
    p.add_argument("--simulate", choices=["annual", "sizing", "none"],
                   default=None, help="annual (default), sizing, or none")
    p.add_argument("--ground-model", choices=["kiva", "simple"], default="kiva",
                   dest="ground_model",
                   help="ground heat transfer for slab-on-grade and basement "
                        "floors. kiva (default) solves a 2D soil domain on "
                             "BOTH proposed and reference where the submitted "
                             "construction supports it; the reference receives the "
                             "physical 3.2.3.3.(3) perimeter treatment. simple "
                             "keeps each Ground boundary on both sides and applies "
                             "a disclosed uniform equivalent-UA approximation to "
                             "the reference. Valid F-factor methods are preserved "
                             "but currently yield NO determination (exit 6) because "
                             "BTAP has no validated NECB factor translation")
    p.add_argument("--unmet-tolerance", type=_unmet_tolerance, metavar="C",
                   dest="unmet_tolerance",
                   help="unmet-hours reporting tolerance in deltaC (0-10) for "
                        "heating and cooling, used by both proposed and "
                        "reference. Default: the model's own value, else "
                        "1.0 (D-135)")
    p.add_argument(
        "--thermal-bridging", choices=["none", *BUILT_IN_PSI_SETS],
        default=DEFAULT_PSI_SET, metavar="SET",
        help="thermal-bridge PSI set for the reference (and NECB 2025 proposed) "
             f"model; default {DEFAULT_PSI_SET!r}. Use 'none' only when the "
             "input already represents effective transmittance")
    p.add_argument("--quick", action="store_true",
                   help="one-week run period - NOT a code determination")
    p.add_argument("--backend", choices=["local", "remote"], default="local",
                   help="local (default) or remote")
    p.add_argument("--no-report", dest="report_html", action="store_false",
                   help="skip the HTML report")
    p.add_argument("--json", action="store_true",
                   help="machine-readable output on stdout")
    p.add_argument("--quiet", action="store_true", help="no progress ticker")

    group = p.add_argument_group(
        "space types - required when the model is not already NECB-tagged")
    group.add_argument("--space-type", metavar="SPEC",
                       help='"BuildingType/SpaceType" applied to every '
                            "floor-area space")
    group.add_argument("--space-type-map", metavar="FILE",
                       help='JSON {"space name": ["BuildingType","SpaceType"]}')
    group.add_argument("--shw-fuel", metavar="FUEL",
                       help="service-water fuel, e.g. NaturalGas")
    group.add_argument("--hvac-system", metavar="NAME",
                       help="proposed HVAC from the catalog")

    costing = p.add_argument_group(
        "costing - priced tables are not shipped; point at your own")
    costing.add_argument("--costs-csv", metavar="PATH",
                         help="licensed unit-cost table")

    header = p.add_argument_group("report header")
    for flag in ("project", "address", "permit", "prepared-by", "por", "date"):
        header.add_argument(f"--{flag}", metavar="VALUE")

    p.add_argument("-h", "--help", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--version", action="store_true", help=argparse.SUPPRESS)
    return p


#: report-header flag -> report_options key (Ruby's flag map)
_HEADER_KEYS = {"project": "project_name", "address": "address",
                "permit": "permit_number", "prepared_by": "prepared_by",
                "por": "professional_of_record", "date": "date"}


def _collect(o, namespace):
    """argparse namespace -> the Ruby-shaped options dict."""
    ns = vars(namespace)
    for key in ("epw", "ddy", "hdd", "city", "run_dir", "code", "storeys",
                "refrigerated_zones", "kitchen_hood_zones",
                "space_type_vintage", "space_type_overrides",
                "ancillary_spaces", "ancillary_suggestions",
                "ancillary_template", "ancillary_policy",
                "simulate", "quick", "backend", "report_html", "json", "quiet",
                "space_type", "space_type_map", "costs_csv", "ground_model",
                "thermal_bridging", "unmet_tolerance"):
        if ns.get(key) is not None:
            o[key] = ns[key]
    if o["thermal_bridging"] == "none":
        o["thermal_bridging"] = False
    o["list_cities"] = bool(ns.get("list_cities"))
    if ns.get("shw_fuel"):
        o["necb_loads"]["shw_fuel"] = ns["shw_fuel"]
    if ns.get("hvac_system"):
        o["necb_loads"]["hvac_system"] = ns["hvac_system"]
    for flag, key in _HEADER_KEYS.items():
        if ns.get(flag):
            o["report_options"][key] = ns[flag]


_MATURITY = {"a": "alpha", "b": "beta", "rc": "release candidate"}


def _maturity(version):
    """The notice a PRE-RELEASE prints beside its version, or None.

    Derived from the PEP 440 version string itself (`0.4.0a1` is an alpha),
    so it cannot go stale: a final release prints no notice, with nothing to
    remember to remove. Read with a regex rather than `packaging`, which is
    not a runtime dependency."""
    match = re.search(r"\d(a|b|rc)\d+", version or "")
    if not match:
        return None
    return (f"{_MATURITY[match.group(1)]}: the command line, the Python API and "
            "report.json may change between releases")


def _version():
    try:
        from importlib.metadata import version
        return version("canmet-btap")  # the DISTRIBUTION name, not the import name
    except Exception:
        return "dev"


def validate(o):
    """Everything catchable BEFORE the model load. The pipeline's weather
    guard raises for a missing epw/ddy too, but only after the load — a user
    who fat-fingered a path should not wait for that.
    :return: an error message, or None"""
    if not os.path.exists(str(o.get("model"))):
        return f"model not found: {o.get('model')}"

    # Supplied FILE arguments are checked in EVERY mode: these used to sit
    # after the --simulate none early return, so a fat-fingered
    # --space-type-map under none-mode sailed past validation into file I/O
    # and surfaced as exit 5 (internal) instead of the documented usage exit
    # 2. Fixed Ruby-first (found by review, 2026-08-28).
    if o.get("costs_csv") and not os.path.exists(o["costs_csv"]):
        return f"costs csv not found: {o['costs_csv']}"
    if o.get("space_type_map") and not os.path.exists(o["space_type_map"]):
        return f"space-type map not found: {o['space_type_map']}"
    if o.get("space_type_overrides") and not os.path.exists(
            o["space_type_overrides"]):
        return f"space-type override file not found: {o['space_type_overrides']}"
    if o.get("ancillary_spaces") and not os.path.exists(o["ancillary_spaces"]):
        return f"ancillary-space file not found: {o['ancillary_spaces']}"
    if o["simulate"] == "none":
        return None

    if not o.get("epw"):
        return "no --epw given (required unless --simulate none)"
    if not os.path.exists(o["epw"]):
        return f"epw not found: {o['epw']}"

    if not o.get("ddy"):
        stem, ext = os.path.splitext(o["epw"])
        o["ddy"] = stem + ".ddy" if ext.lower() == ".epw" else o["epw"]
    if not os.path.exists(o["ddy"]):
        return (f"ddy not found: {o['ddy']}\n       "
                "a design-day file is required; pass --ddy explicitly if it "
                "is not beside the .epw")

    return None


# ------------------------------------------------------------- marshalling

def compliance_kwargs(o):
    """:return: (model, kwargs) — `model` is positional on
    performance_compliance, so it cannot ride in the kwargs dict."""
    kw = {"code": o["code"], "run_dir": o["run_dir"],
          "simulate": o["simulate"], "report_html": o["report_html"],
          "report_options": default_report_options(o),
          "thermal_bridging": o["thermal_bridging"],
          "ancillary_policy": o["ancillary_policy"]}
    if o.get("epw"):
        # `--simulate none` returns from validation BEFORE the .ddy default is
        # resolved, so the key may be absent while --epw/--city is set. The
        # library already takes `weather.get("ddy")` and requires it only when
        # simulating, so a bracket read here was the whole defect: it raised a
        # bare KeyError('ddy') on the documented `--city X --simulate none`.
        kw["weather"] = {"epw": o["epw"], "ddy": o.get("ddy")}
    if o.get("hdd") is not None:
        kw["hdd"] = o["hdd"]
    # ONE `building` dict, built up: a second assignment silently dropped
    # whichever key was set first. AHJ-11 was unreachable from the CLI
    # altogether (Fable's `131` F9) — the register's reachability statement was
    # true of the Python API only, and a `btap-compliance` user could never
    # meet the referral the register discloses to them.
    building = {}
    if o.get("storeys") is not None:
        building["storeys"] = o["storeys"]
    if o.get("refrigerated_zones"):
        building["refrigerated_zones"] = [name.strip() for name
                                          in str(o["refrigerated_zones"]).split(",")
                                          if name.strip()]
    if o.get("kitchen_hood_zones"):
        building["kitchen_hood_zones"] = [name.strip() for name
                                          in str(o["kitchen_hood_zones"]).split(",")
                                          if name.strip()]
    if o.get("space_type_vintage"):
        building["space_type_vintage"] = o["space_type_vintage"]
    if o.get("space_type_overrides"):
        building["space_type_overrides"] = _space_type_overrides(
            o["space_type_overrides"])
    if o.get("ancillary_spaces"):
        building["ancillary_spaces"] = _ancillary_spaces(o["ancillary_spaces"])
    if building:
        kw["building"] = building
    if o.get("quick"):
        kw["run_period"] = dict(QUICK_RUN_PERIOD)
    if o.get("costs_csv"):
        kw["costs_csv"] = o["costs_csv"]
        kw["costing"] = True
    loads = necb_loads(o)
    if loads:
        kw["necb_loads"] = loads
    if o.get("ground_model"):
        kw["ground_model"] = o["ground_model"]
    if o.get("unmet_tolerance") is not None:
        kw["unmet_tolerance"] = o["unmet_tolerance"]
    return model_argument(o), kw


def _unmet_tolerance(text):
    """argparse type for --unmet-tolerance: deltaC in the IDD's 0-10."""
    from btap import _reporting_tolerance

    try:
        return _reporting_tolerance.validate(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def _ancillary_spaces(path):
    """The --ancillary-spaces file: a JSON object of space name -> host space
    name. A malformed file is a usage error (ValueError -> exit 2)."""
    try:
        with open(path, encoding="utf-8") as handle:
            mapping = json.load(handle)
    except json.JSONDecodeError as error:
        raise ValueError(f"ancillary-space file is not valid JSON: {path}: "
                         f"{error}") from error
    if not isinstance(mapping, dict) or not all(
            isinstance(space, str) and isinstance(host, str)
            for space, host in mapping.items()):
        raise ValueError(
            f"ancillary-space file must be a JSON object of "
            f'"ancillary space": "host space" names: {path}')
    return mapping


def _space_type_overrides(path):
    """Load exact source/destination pair overrides from JSON."""
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key {key!r}")
            result[key] = value
        return result

    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle, object_pairs_hook=unique_object)
    except json.JSONDecodeError as error:
        raise ValueError(
            f"space-type override file is not valid JSON: {path}: {error}") from error
    if (not isinstance(payload, dict) or set(payload) != {"overrides"}
            or not isinstance(payload["overrides"], list)):
        raise ValueError(
            f"space-type override file must contain only an 'overrides' list: {path}")
    return payload["overrides"]


def model_argument(o):
    """A path string is enough UNLESS we have to enumerate space names to
    build the map, in which case load once here and hand over the Model — the
    pipeline's loader takes either, and this avoids a second
    VersionTranslator pass."""
    if not o.get("space_type"):
        return o["model"]

    # Memoized on the options dict: necb_loads calls this to enumerate space
    # names and compliance_kwargs calls it again for the pipeline argument —
    # without the memo the "load once" contract above was a comment, not a
    # behaviour, and the VersionTranslator ran twice. Fixed Ruby-first
    # (found by review, 2026-08-28).
    return _load_model(o)


def _load_model(o):
    if "_loaded_model" in o:
        return o["_loaded_model"]
    import openstudio

    translator = openstudio.osversion.VersionTranslator()
    model = opt(translator.loadModel(openstudio.path(o["model"])))
    if model is None:
        raise ValueError(f"input model could not be loaded: {o['model']}")
    o["_loaded_model"] = model
    return model


def _write_ancillary_suggestions(o, out):
    from btap.codes import resolve
    from btap.codes.necb.hvac import reference

    model = _load_model(o)
    _, kwargs = compliance_kwargs(o)
    building = kwargs.get("building") or {}
    report = reference.ancillary_space_suggestions(
        model, resolve(o["code"]), building=building)
    template = building.get("ancillary_spaces") or {}
    Path(o["ancillary_suggestions"]).write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    Path(o["ancillary_template"]).write_text(
        json.dumps(template, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    print(f"Candidate report: {o['ancillary_suggestions']}", file=out)
    print(f"Declaration template: {o['ancillary_template']}", file=out)
    return EXIT["compliant"]


def necb_loads(o):
    if o.get("space_type_map"):
        with open(o["space_type_map"], encoding="utf-8") as handle:
            map_ = json.load(handle)
    elif o.get("space_type"):
        bt, _, st = o["space_type"].partition("/")
        if not st:
            raise ValueError('--space-type must be "BuildingType/SpaceType"')

        # partofTotalFloorArea matches what the pre-flight checks; mapping
        # plenums would be noise the pre-flight ignores anyway.
        model = model_argument(o)
        map_ = {s.nameString(): [bt, st] for s in model.getSpaces()
                if s.partofTotalFloorArea()}
    else:
        map_ = None
    if map_ is None:
        return None

    return {**o["necb_loads"], "space_type_map": map_}


def default_report_options(o):
    ro = dict(o["report_options"])
    ro.setdefault("date", date.today().strftime("%Y-%m-%d"))
    ro.setdefault("project_name", Path(o["model"]).stem)
    return ro


def select_backend(o):
    """``performance_compliance`` takes no backend: the umbrella calls
    run_energyplus at ~8 sites, so the selection is a process-wide default set
    once here rather than a parameter threaded through every phase.
    :return: an error message, or None on success"""
    if o.get("backend") != "remote":
        # cli.run is in-process API by design (the suites call it
        # repeatedly): a previous run's remote selection must not leak into
        # a later local run, so local EXPLICITLY resets the process-wide
        # default rather than assuming it. Fixed on both sides (found by
        # review, 2026-08-28).
        from btap.simulation import runner

        runner.set_default_backend(None)
        return None

    from btap.simulation import Remote, runner

    remote = Remote()
    if not remote.is_configured():
        return ("--backend remote needs HBIX_SIM_ENDPOINT and HBIX_API_KEY "
                "in the environment")

    runner.set_default_backend(remote)
    return None


# ---------------------------------------------------------------- output

def verdict_exit(result):
    """A shortened run still returns a boolean from the pipeline's evaluate
    (it only sets report['annual'] = False and warns), so the CLI must refuse
    to print a verdict rather than pass a week-long run off as a
    determination."""
    if result.compliant is None:
        return EXIT["no_determination"]
    if result.report.get("annual") is False:
        return EXIT["no_determination"]

    return EXIT["compliant"] if result.compliant else EXIT["not_compliant"]


def emit(result, o, out):
    if o.get("json"):
        print(json.dumps(json_payload(result, o), indent=2), file=out)
        return

    rep = result.report
    print("", file=out)
    print(energy_table(rep), file=out)
    print(verdict_block(result, rep), file=out)
    print(artifact_block(result, o), file=out)


def json_payload(result, o):
    rep = result.report
    warnings = sum(1 for e in (result.audit.entries if result.audit else [])
                   if e.get("level") == "warning")
    return {"compliant": result.compliant, "annual": rep.get("annual"),
            "determination": determination(result, rep),
            "ancillary_policy": rep.get("ancillary_policy"),
            "edition": rep.get("edition"), "code": rep.get("code"),
            "hdd": rep.get("hdd"),
            "tier": rep.get("tier"),
            "percent_of_target": rep.get("percent_of_target"),
            "proposed": slice_energy(rep.get("proposed")),
            "reference": slice_energy(rep.get("reference")),
            "run_dir": result.run_dir,
            "report_html": (os.path.join(result.run_dir,
                                         "compliance_report.html")
                            if o.get("report_html") else None),
            "warnings": warnings}


def slice_energy(section):
    if not section:
        return {}

    keys = ("total_site_kwh", "eui_kwh_per_m2", "floor_area_m2",
            "unmet_occupied_hours", "clean_run")
    return {k: section[k] for k in keys if k in section}


def energy_table(rep):
    """ASCII only, deliberately: the Windows console is CP437/CP1252 and this
    tool must not be the thing that breaks. 'kWh/m2', never a superscript."""
    p_sec = rep.get("proposed") or {}
    r_sec = rep.get("reference") or {}
    rule = "-" * 66
    lines = [rule,
             "%-12s %14s %14s %12s" % ("", "site kWh", "kWh/m2/yr", "area m2"),
             row("Proposed", p_sec)]
    if r_sec:
        lines.append(row("Reference", r_sec))
    margin = margin_line(p_sec, r_sec, rep)
    if margin is not None:
        lines.append(margin)
    unmet = unmet_line(p_sec, r_sec)
    if unmet is not None:
        lines.append(unmet)
    lines.append(rule)
    return "\n".join(lines)


def row(label, sec):
    return "%-12s %14s %14s %12s" % (
        label, num(sec.get("total_site_kwh")), num(sec.get("eui_kwh_per_m2")),
        num(sec.get("floor_area_m2")))


def margin_line(p_sec, r_sec, rep):
    """8.4.1.2.(2) is decided on TOTAL SITE ENERGY, not EUI — the pipeline
    compares total_site_kwh. Both are printed above, but the margin (the
    number the verdict rests on) must be the one the code test actually
    used."""
    pk = p_sec.get("total_site_kwh")
    rk = r_sec.get("total_site_kwh")
    if pk is None or rk is None or rk <= 0:
        return None

    pct = ruby_round(100.0 * (rk - pk) / rk, 1)
    tier = f"   Tier {rep['tier']}" if rep.get("tier") else ""
    verdict = (f"{ruby_str(pct)}% under target" if pct >= 0
               else f"{ruby_str(abs(pct))}% OVER target")
    return "%-12s %14s   %s%s" % ("Margin", num(ruby_round(rk - pk, 1)),
                                  verdict, tier)


def unmet_line(p_sec, r_sec):
    ph = (p_sec.get("unmet_occupied_hours") or {}).get("heating")
    if ph is None:
        return None

    r_unmet = r_sec.get("unmet_occupied_hours") or {}
    p_unmet = p_sec.get("unmet_occupied_hours") or {}
    line = "%-12s heating %s / %s h    cooling %s / %s h" % (
        "Unmet hours", num(ph), num(r_unmet.get("heating")),
        num(p_unmet.get("cooling")), num(r_unmet.get("cooling")))
    tolerance = p_sec.get("unmet_tolerance_c") or {}
    if tolerance.get("heating") is not None:
        if tolerance["heating"] == tolerance.get("cooling"):
            line += f"    (tolerance {ruby_str(tolerance['heating'])} C)"
        else:
            line += (f"    (tolerance heating {ruby_str(tolerance['heating'])} C, "
                     f"cooling {ruby_str(tolerance.get('cooling'))} C)")
    return line


def _wrap_condition(text, width=62, indent=6):
    """Wrap one AHJ condition for the terminal block. The conditions are
    sentences, not labels, and a reader has to be able to act on them.

    Never break at a hyphen: catalogue ids are hyphenated (D-112), and an id
    split across two lines cannot be searched for or copied whole."""
    import textwrap

    lines = textwrap.wrap(str(text), width=width, break_on_hyphens=False)
    pad = " " * indent
    return ("\n" + pad).join(lines) if lines else ""


def determination(result, rep):
    if rep.get("annual") is False:
        return "NO DETERMINATION - run period shortened"
    if result.compliant is None:
        # An explicit reason outranks the usual no-annual-simulation default.
        block = rep.get("no_determination")
        if block:
            return f"NO DETERMINATION - {block['reason']}"
        return "NO DETERMINATION - no annual simulation"
    verdict = "COMPLIANT" if result.compliant else "NOT COMPLIANT"
    # 8.4.x.9.(5) is not implemented for a multi-energy serving system, so the
    # comparison is reported but is NOT a certification. phylroy's decision is
    # INFORMATIONAL: the verdict stays visible and the exit code is unchanged,
    # so the qualification travels INSIDE the verdict string rather than beside
    # it — a one-line summary is the thing most likely to be quoted alone.
    if rep.get("compliance_determination") == "conditional":
        return (f"{verdict} - INFORMATIONAL, AND CONDITIONAL ON APPROVAL BY "
                "THE AUTHORITY HAVING JURISDICTION")
    return verdict


def verdict_block(result, rep):
    rule = "-" * 66
    if rep.get("annual") is False:
        return "\n".join([
            "", "  *** NOT A CODE-COMPLIANT DETERMINATION ***",
            "  The run period was shortened (--quick). 8.4.1.2 requires a "
            "simulated",
            "  year. The comparison above is arithmetic only.", "",
            "  VERDICT: NO DETERMINATION", rule])
    if result.compliant is None:
        block = rep.get("no_determination")
        if block:
            # EVERY cause, not just the first. A model can fail to establish
            # its target in more than one way, and printing one of them is the
            # ambush the accumulation exists to prevent: a submitter fixes what
            # the terminal named, re-runs, and meets a refusal nobody mentioned
            # (Fable, third review of PR #153 — report.json and the audit
            # already carried both, the terminal did not). `causes` is absent
            # from a report written before it existed, so the top-level block
            # stands in for a single cause.
            causes = block.get("causes") or [block]
            lines = ["", "  *** NOT A CODE-COMPLIANT DETERMINATION ***"]
            for cause in causes:
                lines.append(
                    f"  {cause['reason'].capitalize()} "
                    f"({cause.get('article', '')}).".rstrip(". ") + ".")
            if block.get("before_simulation"):
                lines += [
                    "  No sizing or annual simulation was submitted.", ""]
            else:
                lines += ["  The energies above are DIAGNOSTIC only.", ""]
            for cause in causes:
                fix = cause.get("what_would_fix_it")
                if fix:
                    lines += [f"  Fix: {fix}", ""]
            return "\n".join(lines + ["  VERDICT: NO DETERMINATION", rule])
        return "\n".join([
            "", f"  VERDICT: NO DETERMINATION (simulate: {rep.get('simulate')})",
            "  Run with --simulate annual for an 8.4.1.2 determination.", rule])
    verdict = "COMPLIANT" if result.compliant else "NOT COMPLIANT"
    if rep.get("compliance_determination") == "conditional":
        # GENERIC, per D-100. This block used to describe the multi-energy
        # capacity ratio in hardcoded prose, so an AHJ-11 System-5 condition
        # would have been rendered as a boiler-capacity condition. Everything
        # specific now comes from the resolved condition records, which carry
        # each question's own status, title, article, target and the deciding
        # entry's own account.
        reason = rep.get("compliance_determination_reason") or {}
        conditions = reason.get("conditions") or []
        approve = reason.get("ahj_must_approve") or []
        targets = [c["target"] for c in conditions if c.get("target")]
        seen, where = set(), []
        for target in targets:
            if target not in seen:
                seen.add(target)
                where.append(target)
        # SPLIT on ';' first: a condition's article may itself be compound
        # ("8.4.4.9.(5); 8.4.4.9.(6)"), and deduping whole strings printed
        # "8.4.4.9.(5); 8.4.4.9.(5); 8.4.4.9.(6)".
        articles = sorted({part.strip()
                           for c in conditions if c.get("article")
                           for part in str(c["article"]).split(";")
                           if part.strip()})
        ids = reason.get("ahj_ids") or []
        return "\n".join([
            "", "  *** NOT A CODE-COMPLIANT DETERMINATION ***",
            f"  {len(ids)} question(s) in the AHJ register "
            f"({', '.join(ids)}) were raised by this",
            "  run's modelling choices and require approval before the "
            "comparison above",
            "  can support compliance. It is INFORMATIONAL only and is not "
            "evidence of",
            "  compliance.",
            *([f"  Governing: {'; '.join(articles)}"] if articles else []),
            *([f"    - {s}" for s in where] if where else []),
            "",
            "  CONDITIONAL: the authority having jurisdiction must accept the "
            "conditions",
            "  below. Each says whether it is an ALTERNATIVE SOLUTION — the "
            "text decides",
            "  the requirement and this tool does not meet it — or an "
            "INTERPRETATION the",
            "  text does not settle.",
            *[f"    - {_wrap_condition(a)}" for a in approve],
            "",
            f"  VERDICT: {verdict} - INFORMATIONAL, AND CONDITIONAL ON "
            "APPROVAL BY THE",
            "           AUTHORITY HAVING JURISDICTION",
            f"  ({rep.get('code_label')}, Division B, Article 8.4.1.2; "
            f"see {reason.get('ahj_register')})", rule])
    return "\n".join([
        "", f"  VERDICT: {verdict}   ({rep.get('code_label')}, Division B, "
            "Article 8.4.1.2)", rule])


def artifact_block(result, o):
    dir = result.run_dir
    lines = [""]
    if o.get("report_html"):
        lines.append(f"  Report   {os.path.join(dir, 'compliance_report.html')}")
    lines.append(f"  Audit    {os.path.join(dir, 'audit.txt')}")
    lines.append(f"  Data     {os.path.join(dir, 'report.json')}")
    if result.report.get("ancillary_policy"):
        lines.append(
            "  Ancillary mapping "
            f"{os.path.join(dir, 'effective_ancillary_spaces.json')}")
        lines.append(
            "  Provenance "
            f"{os.path.join(dir, 'ancillary_provenance.json')}")
        if (result.report["ancillary_policy"].get("policy") == "strict"
                and result.report["ancillary_policy"].get(
                    "unresolved_blocks")):
            lines.append(
                "  Suggestions "
                f"{os.path.join(dir, 'ancillary_suggestions.json')}")
            lines.append(
                "  Template "
                f"{os.path.join(dir, 'ancillary_spaces.template.json')}")
    warns = sum(1 for e in (result.audit.entries if result.audit else [])
                if e.get("level") == "warning")
    if warns > 0:
        lines.append(f"  {warns} warning(s) recorded - see audit.txt")
    return "\n".join(lines)


def preflight_help(err_obj, o, err):
    print("", file=err)
    print("ERROR: the model was REJECTED before any simulation ran.", file=err)
    print("", file=err)
    print(str(err_obj), file=err)  # already carries per-type did-you-mean hints
    if ("space type(s) do not resolve" in str(err_obj)
            and not (o.get("space_type") or o.get("space_type_map"))):
        print("", file=err)
        print("Fix: tag each space type with standardsBuildingType + "
              "standardsSpaceType", file=err)
        print("from the NECB catalog, or re-run with the on-ramp, e.g.",
              file=err)
        print('  --space-type "Space Function/Office enclosed > 25 m2"',
              file=err)
    note = audit_note(o.get("run_dir"))
    if note:
        print(note, file=err)


def audit_note(run_dir):
    """The pipeline runs its failure flush before re-raising, so an audit
    trail exists even for a crash. Saying so turns a dead end into a next
    step."""
    if not (run_dir and os.path.exists(os.path.join(str(run_dir),
                                                    "audit.txt"))):
        return ""

    return ("\nA partial audit trail was written to "
            f"{os.path.join(run_dir, 'audit.txt')}")


def num(v):
    if v is None:
        return "-"
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return str(v)

    rounded = ruby_round(v)
    digits = str(abs(rounded))
    grouped = ",".join(reversed(
        [digits[::-1][i:i + 3][::-1] for i in range(0, len(digits), 3)]))
    whole = ("-" if rounded < 0 else "") + grouped
    if isinstance(v, float) and abs(v) < 1000:
        return ruby_str(ruby_round(v, 1))
    return whole


class Weather:
    """Weather resolution for --city.

    A demo that needs the network is a bad demo, so bundled files win and the
    download is only the long tail. Both the .ddy and the .stat must land
    BESIDE the .epw: attach_weather needs the design days, and the climate
    resolver reads the .stat next to the EPW before falling back to Table
    C-1."""

    @staticmethod
    def search():
        """Where to look for bundled weather, most authoritative first.
        BTAP_HOME is what a launcher actually sets; the checkout paths serve
        development (an installed wheel bundles no weather)."""
        checkout = Path(__file__).resolve().parents[3]   # src/btap/codes -> root
        candidates = []
        home = os.environ.get("BTAP_HOME") or os.environ.get("NECB_HOME")
        if home:
            candidates.append(os.path.join(home, "weather"))
        candidates.append(str(checkout / "tests" / "fixtures" / "weather"))
        return candidates

    @staticmethod
    def dirs():
        return [d for d in Weather.search() if os.path.isdir(d)]

    @staticmethod
    def available():
        """Earlier directories win: BTAP_HOME must not be shadowed by a
        checkout path that happens to exist."""
        found = {}
        for d in reversed(Weather.dirs()):
            for f in sorted(_glob.glob(os.path.join(d, "*.epw"))):
                found[Weather.city_of(f)] = f
        return found

    @staticmethod
    def city_of(path):
        """'CAN_ON_Toronto.Intl.AP.716240_CWEC2020.epw' -> 'toronto'"""
        parts = os.path.basename(path).split("_")
        third = parts[2] if len(parts) > 2 else ""
        return third.split(".")[0].lower()

    @staticmethod
    def catalogue_text():
        found = Weather.available()
        if not found:
            return "No weather files found in this installation."

        lines = ["Weather files available to --city:"]
        for city, path in sorted(found.items()):
            lines.append("  %-14s %s" % (city, os.path.basename(path)))
        return "\n".join(lines)

    @staticmethod
    def resolve(o):
        """:return: an error message, or None on success"""
        if not o.get("city"):
            return None
        if o.get("epw"):
            return "--city and --epw are mutually exclusive"

        available = Weather.available()
        match = available.get(o["city"].lower())
        if not match:
            return (f"unknown city: {o['city']}\n       "
                    f"known: {', '.join(sorted(available))}\n       "
                    "or pass --epw with an explicit path")

        o["epw"] = match
        return None


class Progress:
    """The pipeline has no callback hook and a real run is 40-90 minutes, so
    a silent terminal reads as a hang. Watch the run dir for the phase
    directories appearing instead — no API change, and it is what makes the
    demo watchable.

    Port note: the ticker is a daemon thread with a cooperative stop Event —
    Ruby's ``Thread#kill`` has no Python equivalent, and Ruby stops it in six
    places, so ``stop`` must be just as callable from every one of them
    (``run`` calls it on every path, and it is None-safe)."""

    PHASES = (("proposed_sizing", "proposed sizing run"),
              ("proposed_annual", "proposed annual run"),
              ("reference_sizing", "reference sizing run"),
              ("reference_annual", "reference annual run"))

    @staticmethod
    def start(run_dir, out):
        stop_event = threading.Event()
        seen = {}
        started = time.monotonic()

        def watch():
            while not stop_event.is_set():
                for dir_name, label in Progress.PHASES:
                    if seen.get(dir_name):
                        continue
                    if not os.path.isdir(os.path.join(str(run_dir), dir_name)):
                        continue

                    seen[dir_name] = True
                    print("  [%s] %-28s started"
                          % (Progress.stamp(started), label), file=out)
                stop_event.wait(2)

        thread = threading.Thread(target=watch, daemon=True)
        thread.start()
        return (thread, stop_event)

    @staticmethod
    def stop(ticker):
        if ticker is None:
            return

        thread, stop_event = ticker
        stop_event.set()
        thread.join(timeout=5)

    @staticmethod
    def stamp(started):
        secs = round(time.monotonic() - started)
        return "%02d:%02d" % (secs // 60, secs % 60)


def main():
    """Console-script entry point. ``os._exit`` mirrors the Ruby shim's
    ``exit!``: set the status without unwinding — but it skips atexit and
    does NOT flush, so flush first."""
    code = run(sys.argv[1:])
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


if __name__ == "__main__":
    main()
