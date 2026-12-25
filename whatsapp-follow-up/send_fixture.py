# SPDX-License-Identifier: MIT

import os
import sys
from pathlib import Path
from urllib.request import Request, urlopen

secret = os.getenv("WEBHOOK_SECRET")
if not secret:
    raise SystemExit("Set WEBHOOK_SECRET to the value the server uses.")
url = f"http://localhost:{os.getenv('PORT', '8788')}/webhooks/omnidimension/{secret}"
folder = Path(__file__).with_name("fixtures")
for name in sys.argv[1:] or sorted(path.stem for path in folder.glob("*.json")):
    request = Request(url, data=(folder / f"{name}.json").read_bytes(), headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(request) as response:
        print(name, response.status, response.read().decode())
