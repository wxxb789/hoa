# Microsoft / Azure Source IP Attribution

The goal is not "find a city", but to answer three concrete questions:

1. Is the IP in Microsoft / Azure space (`AS8075` or another Microsoft-owned block)?
2. Is it **generic compute egress** or a **dedicated platform service** (Bastion, Front Door, etc.)?
3. Is it a dedicated customer resource or a shared platform egress pool?

## Step 1: ipinfo (skip PTR)

```bash
curl -s --max-time 10 "https://ipinfo.io/<IP>/json" \
  | tr ',' '\n' | grep -E '"(city|region|country|org)"'
```

- Azure blocks rarely carry PTR records; an empty `dig -x` is normal and not suspicious.
- `org` showing `AS8075 Microsoft Corporation` is the starting signal; `city` reflects the **data
  center region**, not the user's physical location.

## Step 2: Microsoft ServiceTag JSON (service classification)

The download page publishes the current dated JSON filename (guessing a date returns 404). Fetch
the page, extract the `ServiceTags_Public_*.json` `<a href>` with stdlib `html.parser`, download
into a scoped `TemporaryDirectory`, and match target IPs sorted by **longest prefix** (most
specific CIDR first) to inspect whether any non-`AzureCloud` service tag matches:

```python
import ipaddress
import json
import tempfile
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

PAGE_URL = "https://www.microsoft.com/en-us/download/details.aspx?id=56519"
TARGETS = ["203.0.113.10", "203.0.113.20"]  # replace with observed source IPs


class _ServiceTagLinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.json_url: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a" or self.json_url is not None:
            return
        href = dict(attrs).get("href") or ""
        if (
            href.startswith("https://download.microsoft.com/")
            and "ServiceTags_Public_" in href
            and href.endswith(".json")
        ):
            self.json_url = href


with urllib.request.urlopen(PAGE_URL, timeout=15) as resp:
    page_html = resp.read().decode("utf-8", errors="replace")

parser = _ServiceTagLinkParser()
parser.feed(page_html)
if not parser.json_url:
    raise RuntimeError("ServiceTags_Public JSON link not found on Microsoft download page")

with tempfile.TemporaryDirectory() as tmpdir:
    tag_file = Path(tmpdir) / "ServiceTags.json"
    with urllib.request.urlopen(parser.json_url, timeout=30) as resp:
        tag_file.write_bytes(resp.read())
    data = json.loads(tag_file.read_text(encoding="utf-8"))

parsed_targets = [ipaddress.ip_address(t) for t in TARGETS]
matches: list[tuple[int, str, str, str, str]] = []
for value in data.get("values", []):
    props = value.get("properties", {})
    for cidr in props.get("addressPrefixes", []):
        net = ipaddress.ip_network(cidr)
        for target in parsed_targets:
            if target.version == net.version and target in net:
                matches.append((net.prefixlen, str(target), value["name"], props.get("region", ""), cidr))

for prefixlen, target, name, region, cidr in sorted(matches, key=lambda r: (r[1], -r[0], r[2])):
    print(f"{target}  /{prefixlen}  {name}  region={region}  cidr={cidr}")
```

## Interpreting results

| Match | Conclusion |
|---|---|
| Only `AzureCloud` + `AzureCloud.<region>` | Generic compute egress in that region (VM, LB outbound, NAT pool) |
| `AzureBastion.<region>` | Forwarded through Azure Bastion |
| `AzureFrontDoor.*` | Forwarded through Azure Front Door |
| No match in ServiceTags | Not public Azure ServiceTag space: Microsoft corporate, partner, or reclaimed range—classify via standard ASN/RIR lookup |

## Attribution limits

- Multiple IPs across distinct `/16` blocks connecting within the same second indicate a **shared
  egress pool** (corporate proxy, PaaS, NAT pool), not a single fixed host.
- A client's `curl https://api.ipify.org` address may never appear in server logs if a corporate
  proxy NATs outbound traffic to regional egress IPs.
- City and ASN never prove machine identity. To bind a specific client machine, have the operator
  open one fresh connection and correlate the exact timestamp and source IP.
