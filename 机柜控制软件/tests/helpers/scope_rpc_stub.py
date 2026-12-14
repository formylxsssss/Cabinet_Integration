"""Test-only USB worker: all instrument data are simulated."""

from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from instrument_control.scope_process import receive, send
from instrument_control.scope_simulator import ScopeSimulator

simulator = ScopeSimulator()
hang = False
hang_data = False
while True:
    try:
        identifier, method, arguments = receive(sys.stdin.buffer)
    except EOFError:
        break
    if method == "open":
        result = None
    elif method == "write" and arguments == ("TEST:HANG ON",):
        hang, result = True, None
    elif method == "write" and arguments == ("TEST:HANG DATA",):
        hang_data, result = True, None
    elif (method == "query" and arguments == ("BLOCK",)) or (method == "query_block" and hang) or (method == "query" and arguments == (":WAV:DATA?",) and hang_data):
        time.sleep(60)
        result = "late-result"
    elif method == "query" and arguments == ("FAIL",):
        send(sys.stdout.buffer, (identifier, False, "simulated USB failure"))
        continue
    elif method == "query" and arguments == ("EXIT",):
        break
    else:
        result = getattr(simulator, method)(*arguments)
    send(sys.stdout.buffer, (identifier, True, result))
