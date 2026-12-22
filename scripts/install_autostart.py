"""Make Kora start by herself every time you log in to Windows (run via install_autostart.bat).

Creates Task Scheduler entries for: your live MT5 terminal, your demo MT5 terminal (if MT5_DEMO_PATH
is set), the Kora service, the dashboard and the demo reader. Remove them with:  python scripts/install_autostart.py --remove
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dotenv import dotenv_values  # noqa: E402

TASKS = ["Kora MT5 live", "Kora MT5 demo", "Kora service", "Kora dashboard", "Kora demo reader"]


def task(name: str, command: str, delay: str | None = None) -> bool:
    args = ["schtasks", "/create", "/tn", name, "/sc", "onlogon", "/rl", "limited", "/f", "/tr", command]
    if delay:
        args += ["/delay", delay]
    r = subprocess.run(args, capture_output=True, text=True)
    print(("  [ok]   " if r.returncode == 0 else "  [!!]   ") + name + ("" if r.returncode == 0 else f": {r.stderr.strip()}"))
    return r.returncode == 0


def main():
    if sys.platform != "win32":
        raise SystemExit("This sets up Windows Task Scheduler - run it on your Windows PC.")
    if "--remove" in sys.argv:
        for t in TASKS:
            subprocess.run(["schtasks", "/delete", "/tn", t, "/f"], capture_output=True)
        print("Removed Kora's autostart tasks.")
        return
    env = dotenv_values(ROOT / ".env")
    print("Setting Kora to start when you log in to Windows:")
    for key, name in (("MT5_PATH", "Kora MT5 live"), ("MT5_DEMO_PATH", "Kora MT5 demo")):
        path = (env.get(key) or "").strip().strip('"')
        if path and os.path.isfile(path):
            task(name, f'"{path}"')
        elif path:
            print(f"  [--]   {name}: {key} in .env points to a missing file ({path}) - skipped")
    # give MT5 a minute to open and log in before Kora connects
    task("Kora service", f'"{ROOT / "run_kora.bat"}"', "0001:00")
    task("Kora dashboard", f'"{ROOT / "run_dashboard.bat"}"', "0000:30")
    if (env.get("MT5_DEMO_PATH") or "").strip():
        task("Kora demo reader", f'cmd /c start "Kora demo reader" /min "{ROOT / "run_demo_mirror.bat"}"', "0001:30")
    print("\nDone. After your next log-in, MT5, Kora and the dashboard start by themselves (Kora waits a minute for MT5).")
    print("To remove:  python scripts\\install_autostart.py --remove")


if __name__ == "__main__":
    main()
