import os
import runpy
import sys
import traceback

base = os.path.dirname(os.path.abspath(__file__))
os.chdir(base)
sys.path.insert(0, base)
log_dir = os.path.join(os.environ.get("LOCALAPPDATA", base), "AnaAssistant")
os.makedirs(log_dir, exist_ok=True)
log_path = os.path.join(log_dir, "startup.log")
with open(log_path, "a", encoding="utf-8", buffering=1) as log:
    import datetime
    log.write("\n--- ANA launch " + datetime.datetime.now().isoformat() + " ---\n")
    sys.stdout = log
    sys.stderr = log
    try:
        runpy.run_path(os.path.join(base, "ana.pyw"), run_name="__main__")
    except Exception:
        traceback.print_exc(file=log)
