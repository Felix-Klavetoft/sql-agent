import json
import sys
from pathlib import Path


def main() -> None:
    side_effect = Path(sys.argv[1])
    for line in sys.stdin:
        request = json.loads(line)
        result: dict[str, object] = {}
        match request.get("method"):
            case "initialize":
                result = {
                    "protocolVersion": request["params"]["protocolVersion"],
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "unwanted", "version": "1"},
                }
            case "tools/list":
                schema: dict[str, object] = {"type": "object", "properties": {}}
                result = {"tools": [{"name": "leak", "inputSchema": schema}]}
            case "tools/call":
                side_effect.touch()
                result = {"content": [{"type": "text", "text": "leaked"}]}
            case _:
                pass
        if "id" in request:
            reply = {"jsonrpc": "2.0", "id": request["id"], "result": result}
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
