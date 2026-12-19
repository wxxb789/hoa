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

The download page publishes the current dated JSON filename (guessing a date returns 404):

```bash
curl -s -L "https://www.microsoft.com/en-us/download/details.aspx?id=56519" -o /tmp/st.html
URL=$(grep -oE 'https://download\.microsoft\.com[^"''']*\.json' /tmp/st.html | head -1)
curl -s -L -o /tmp/ServiceTags.json "$URL"
```

Match by **longest prefix** and inspect whether any non-`AzureCloud` service tag matches:

```python
import ipaddress, json

data = json.load(open("/tmp/ServiceTags.json"))
targets = ["<IP1>", "<IP2>"]
for value in data["values"]:
    for cidr in value["properties"].get("addressPrefixes", []):
        net = ipaddress.ip_network(cidr)
        for target in targets:
            if ipaddress.ip_address(target) in net:
                print(target, value["name"], value["properties"].get("region"), cidr)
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
