"""Compare locked-screen load paths in isolated, headless processes.

No real owner database, credentials, microphones, providers or sessions are used.
RSS is whole-process peak memory, not a promise about active assistant RAM.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
PROBE = r'''
import json, resource, sys, tempfile, time
from pathlib import Path
start = time.perf_counter()
if sys.argv[1] == 'previous':
    import main
    from PyQt6.QtWidgets import QApplication, QInputDialog, QLineEdit
    app = QApplication([])
    dialog = QInputDialog()
    dialog.setInputMode(QInputDialog.InputMode.TextInput)
    dialog.setTextEchoMode(QLineEdit.EchoMode.Password)
    dialog.setLabelText('Zenith password (enroll locally with python -m core.owner_auth):')
    dialog.show(); app.processEvents()
else:
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtGui import QFont
    from core.owner_dialog import OwnerDialog
    from core.owner_auth import OwnerAuth
    app = QApplication([])
    app.setFont(QFont('Helvetica Neue', 12))
    temporary = tempfile.TemporaryDirectory()
    auth = OwnerAuth(Path(temporary.name) / 'owner.sqlite3')
    dialog = OwnerDialog(auth)
    dialog.show()
    app.processEvents()
print(json.dumps({'seconds':time.perf_counter()-start,
                  'peak_rss_mib':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1048576}))
dialog.close()
'''


def benchmark(samples=3):
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    results = {"previous": [], "current": []}
    for _ in range(samples):
        for phase in results:
            process = subprocess.run([sys.executable, "-c", PROBE, phase], cwd=ROOT,
                                     env=env, capture_output=True, text=True, timeout=30)
            if process.returncode:
                raise RuntimeError(f"Startup probe {phase} failed: {process.stderr[-1000:]}")
            results[phase].append(json.loads(process.stdout.strip().splitlines()[-1]))
    medians = {phase: {key: round(statistics.median(row[key] for row in rows), 3)
                       for key in ("seconds", "peak_rss_mib")}
               for phase, rows in results.items()}
    return {"method": "headless locked-screen paths; fresh processes; temporary auth state; no live session",
            "samples_per_path": samples, "python": sys.version.split()[0],
            "medians": medians, "samples": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=3, choices=range(1, 11))
    args = parser.parse_args()
    print(json.dumps(benchmark(args.samples), indent=2))


if __name__ == "__main__":
    main()
