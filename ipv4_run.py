# Run a market-lab module with IPv4 only: this network's IPv6 times out (21 s per connection).
#   .venv\Scripts\python -u ipv4_run.py app.py       start the dashboard
#   .venv\Scripts\python -u ipv4_run.py lab.setup    refresh the data and backtest
import runpy
import socket
import sys

_orig = socket.getaddrinfo
socket.getaddrinfo = lambda *a, **k: [x for x in _orig(*a, **k) if x[0] == socket.AF_INET] or _orig(*a, **k)

sys.path.insert(0, ".")  # the market-lab folder (run from there)
mod = sys.argv[1]
sys.argv = sys.argv[1:]
if mod.endswith(".py"):
    import os
    os.chdir(os.path.dirname(os.path.abspath(mod)))  # app.py expects to run from its own folder
    sys.path.insert(0, os.getcwd())
    runpy.run_path(mod, run_name="__main__")
else:
    runpy.run_module(mod, run_name="__main__", alter_sys=True)
