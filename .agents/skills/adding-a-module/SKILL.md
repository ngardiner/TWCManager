---
name: adding-a-module
description: Add a TWCManager module (an EMS energy source, a Pricing source, a Status publisher, a Logging target or a Vehicle integration), or add a setting to an existing one. Use when asked to support a new inverter, meter, tariff, broker, database or car service.
---

# Adding a module

`TYPE` is the directory under `lib/TWCManager/` (`EMS`, `Pricing`, `Status`, `Logging`, `Vehicle`). `NAME` is the class name, which is also the file name.

1. **Find the nearest sibling.** Choose the existing module of the same type that is most like the new one (the same protocol, polling or push, cloud or local). Copy its shape. Done when you can name the sibling.

2. **Learn what the core calls.** Run `git grep -n 'getModulesByType("TYPE")' lib`. The calls you find are the interface that the module must provide:

   | Type | The core calls |
   |---|---|
   | EMS | `getConsumption()`, `getGeneration()` in watts, and `getConsumptionAmps()` if present. A module that reads the grid meter sets `importW` and `exportW`, in watts, and `maxAmpsAllowedFromGrid` is then held against them (`TWCMaster.pollEMS`) |
   | Pricing | `getCapabilities()`, `getImportPrice()`, `getExportPrice()`, `update()`. A forecast source subclasses `ForecastingPricing` in `Pricing/Forecast.py` |
   | Status | `setStatus(twcid, key_underscore, key_camelcase, value, unit)` |
   | Vehicle | `providers()`. Read `lib/TWCManager/Vehicle/AGENTS.md` first. A Vehicle module changes how cars are read and commanded: agree the design with the person you work for before you write it |

   Done when every call has a method in your plan.

3. **Write `lib/TWCManager/TYPE/NAME.py`.**
   - The constructor takes `master`. It reads its settings from the config section that `TWCMaster.translateModuleNameToConfig` names: `sources.NAME` for EMS, `pricing.NAME` without the `Pricing` suffix, `status.NAME` without `Status`, `logging.NAME` without `Logging`. Vehicle modules read `vehicle.<key>` themselves.
   - If the module is disabled or a required setting is missing, call `master.releaseModule("lib.TWCManager.TYPE", self.__class__.__name__)` and return.
   - A setting that holds a credential uses a key name in `SECRET_CONFIG_KEYS` (`lib/TWCManager/Control/HTTPControl.py`), such as `password`, `token` or `apiKey`, or you add its name to that set. Otherwise `/api/getConfig` shows it to anyone on the network.
   - Every network call has a timeout. A failed read logs once and returns the last value or 0. It never raises into the core.
   - Cache answers for the poll interval, as the sibling does. The core calls EMS modules often.
   - Log with `logger = LoggerFactory.get_logger("NAME", "TYPE")`.

4. **Register it.** Add `"TYPE.NAME"` to `modules_available` in `lib/TWCManager/TWCManager.py`, beside its type.

5. **Add a dependency only if you must.** Ask first. Add it to both `requirements.txt` and `setup.py`, with the same version range.

6. **Configuration.** Add a block to `etc/twcmanager/config.json`, disabled, with a comment for each setting. TWCManager drops each line that starts with `#` or `//`, and everything after a `#` on other lines, then reads the rest as YAML. So a value cannot contain `#`. Done when the file still loads:

   ```sh
   python - etc/twcmanager/config.json <<'EOF'
   import sys, yaml
   text = ""
   for line in open(sys.argv[1]):
       if line.lstrip().startswith(("//", "#")):
           text += "\n"
       else:
           text += line.replace("\t", " ").split("#")[0]
   print(sorted(yaml.safe_load(text)))
   EOF
   ```

7. **Documentation.** Write `docs/modules/TYPE_NAME.md` in the form of the sibling's page: Introduction, Requirements, Configuration with a table of settings, and a JSON example. Add a row to the module table for its type in `README.md`.

8. **Tests.** Write `tests/unit/test_NAME.py` with the skill `writing-tests`. Replace the vendor with `requests_mock` (or the edge that the module uses), and use an answer that has all the documented fields. Cover at least: a good answer gives the right watts or price, a failed or malformed answer gives the documented fallback, and the module releases itself when disabled or misconfigured. Done when each test has failed once against a wrong expected value.

9. **Release note.** Add `changes/NAME.feature.md`, for example "Add Victron energy readings over Modbus TCP." Read `changes/README.md`.

10. **Run the checks.** `python contrib/lint_rules.py`, `pytest tests/unit -n auto`, and Black. Done when all pass. In your report, say whether you ran the module against a real device or service. If you did not, say so.
