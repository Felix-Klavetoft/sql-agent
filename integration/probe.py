import json
import socket
import sys
from concurrent.futures import ThreadPoolExecutor

SECONDS = 3


def answers(address: str) -> bool:
    host, _, port = address.rpartition(":")
    try:
        socket.create_connection((host, int(port)), timeout=SECONDS).close()
    except OSError:
        return False
    return True


addresses = sys.argv[1:]
with ThreadPoolExecutor(max_workers=len(addresses)) as threads:
    found = zip(addresses, threads.map(answers, addresses), strict=True)
    sys.stdout.write(json.dumps(dict(found)))
