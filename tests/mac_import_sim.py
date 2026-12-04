"""Import every Mac-reachable module as if on a Mac (see tests/mac_pretend.py).
Run by tests/test_mac_shared.py in a separate process (it changes sys.platform), as:  python -I tests/mac_import_sim.py <project folder>
Prints one line of JSON: how many modules were tried and which failed to import for a reason that is the project's own
(a package this computer lacks, like elevenlabs, is not counted)."""
import importlib, json, os, sys

ROOT = sys.argv[1]
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
os.chdir(ROOT)

import mac_pretend
mac_pretend.pretend()

mods = sorted(f[:-3] for f in os.listdir(ROOT) if f.endswith(".py") and not f.startswith("_")
              and f[:-3] not in mac_pretend.WINDOWS_ONLY_MODULES and not f.startswith("spatial_"))
mods += ["mac." + f[:-3] for f in sorted(os.listdir(os.path.join(ROOT, "mac"))) if f.endswith(".py")
         and f not in ("__main__.py", "entry.py")]
local = {m.split(".")[0] for m in mods} | {"mac"}
bad = []
for m in mods:
    try:
        importlib.import_module(m)
    except ModuleNotFoundError as exc:
        if (exc.name or "").split(".")[0] in local:       # one of our own modules is missing: a real problem
            bad.append((m, f"ModuleNotFoundError: {exc}"))
        # a third-party package that this PC lacks (elevenlabs, spotipy…): not what is tested here
    except ImportError as exc:
        bad.append((m, f"ImportError: {exc}"))
    except BaseException as exc:                              # noqa: BLE001
        bad.append((m, f"{type(exc).__name__}: {exc}"))
print(json.dumps({"modules": len(mods), "bad": bad}))
