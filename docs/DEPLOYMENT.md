# Deployment Guide — Data Classification in Flight (UDF)

Step-by-step build of the SSLO + ICAP classifier demo in UDF. Do the phases in
order. Each phase ends with a check, so if something breaks you know which
layer it is in. For the design behind this, see [ARCHITECTURE.md](ARCHITECTURE.md).

**Time:** about 2 hours the first time, most of it in SSLO.

---

## Phase 0 — Plan the addresses

Fill this in for your UDF blueprint before you start. The values shown are
**examples only**; every command below uses these placeholder names.

| Name used in this guide | Example | Your value |
| --- | --- | --- |
| `CLIENT_NET` (client VLAN) | 10.1.10.0/24 | |
| `SSLO_CLIENT_SELF` (SSLO self IP on client VLAN, client default gateway) | 10.1.10.245 | |
| `SERVICE_NET` (network SSLO uses to reach the classifier) | 10.1.30.0/24 | |
| `CLASSIFIER_IP` (Ubuntu A) | 10.1.30.50 | |
| `OUTBOUND_NET` (SSLO egress VLAN toward the repo) | 10.1.20.0/24 | |
| `REPO_IP` (Ubuntu B) | 10.1.20.80 | |
| `REPO_NAME` | repo.lab.local | |
| `WIN_CLIENT_IP` | 10.1.10.50 | |

Rules that must hold:

- Clients reach `REPO_IP` **only through SSLO**: their default route is `SSLO_CLIENT_SELF`.
- SSLO can reach `CLASSIFIER_IP:1344`.
- The repo is **HTTPS**. SSLO ICAP inspects HTTP; an SMB share is not handed to ICAP.

**Scaled-down option (one Ubuntu VM):** run the classifier and the repo on the same VM with two
NICs, one on `SERVICE_NET` and one on `OUTBOUND_NET`. Everything below still applies; just run
Phase 1 and Phase 2 on the same host.

---

## Phase 1 — Classifier host (Ubuntu A)

### 1.1 Install packages and the code

```bash
sudo apt update
sudo apt install -y git python3-venv python3-dev tesseract-ocr
sudo mkdir -p /opt/dcl-lab && sudo chown "$USER" /opt/dcl-lab
git clone https://github.com/therealnoof/dcl-sslo-lab.git /opt/dcl-lab   # private: use a token or deploy key
cd /opt/dcl-lab

python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install torch --index-url https://download.pytorch.org/whl/cpu    # CPU-only; skip on a GPU host
pip install -r requirements.txt
```

On a GPU host (for example a T4), install the CUDA build of PyTorch instead of the CPU line. The
code uses the GPU automatically.

### 1.2 Check the code works

```bash
python -m pytest -q          # expect: 16 passed
tesseract --version          # expect: tesseract 4.1 or newer (22.04 ships 4.1.1, 24.04 ships 5.x)
```

### 1.3 Download the embedding model once

The service loads `BAAI/bge-small-en-v1.5` at startup. Download it now while the host has
internet, so the service never depends on it later:

```bash
python -c "from sentence_transformers import SentenceTransformer as S; S('BAAI/bge-small-en-v1.5')"
```

### 1.4 Build the corpus and calibrate

```bash
python datagen/generate_corpus.py --out corpus --per-profile 10   # 90 docs + manifest.csv
python tools/evaluate.py --corpus corpus
```

Read the last lines of the report:

```
Sensitive-content score  spillage docs: min 0.xx ...
                         clean docs   : max 0.yy ...
```

Set `policy.spillage_threshold` in `config.yaml` to a value **between** the clean max and the
spillage min. Re-run `evaluate.py` and confirm label and action accuracy are 100% and the
spillage flags fire. If the two ranges overlap, add better seed sentences to `examples/` and repeat.

Leave `spillage_action: log` for the demo unless you deliberately want spillage blocked.

### 1.5 Run as services

```bash
sudo cp systemd/dcl-icap.service systemd/dcl-dashboard.service /etc/systemd/system/
# The service files run as User=ubuntu. If you installed as root (files in /opt/dcl-lab
# owned by root), either change User= to root in both files, or hand the folder over:
#   sudo chown -R ubuntu:ubuntu /opt/dcl-lab
# Otherwise the service can't write logs/events.jsonl.
sudo systemctl daemon-reload
sudo systemctl enable --now dcl-icap dcl-dashboard
sudo systemctl status dcl-icap --no-pager      # expect: "ICAP listening on 0.0.0.0:1344"
```

For an air-gapped host, add `Environment=HF_HUB_OFFLINE=1` under `[Service]` in
`dcl-icap.service` so the model loads from the local cache only.

### 1.6 Open the firewall (if ufw is on)

```bash
sudo ufw allow from <SERVICE_NET> to any port 1344 proto tcp   # ICAP from SSLO
sudo ufw allow 8090/tcp                                        # dashboard
```

### ✅ Check 1 — the classifier answers like an ICAP server

From any other Linux host with the repo cloned (or from Ubuntu A itself):

```bash
python tools/icap_client.py --host <CLASSIFIER_IP> --options
python tools/icap_client.py --host <CLASSIFIER_IP> sample_corpus/unclassified_01.txt sample_corpus/secret_02.docx
```

Expected:

```
ICAP/1.0 200 OK  ... Methods: REQMOD ...
unclassified_01.txt   ALLOW (forwarded) X-Data-Class: UNCLASSIFIED
secret_02.docx        BLOCK (403 page returned)
```

Open `http://<CLASSIFIER_IP>:8090`. Both files should appear on the dashboard.
Then clear the test entries so the demo starts clean: `: > /opt/dcl-lab/logs/events.jsonl`

---

## Phase 2 — Repository host (Ubuntu B)

```bash
sudo apt update && sudo apt install -y git python3-venv
sudo mkdir -p /opt/dcl-lab && sudo chown "$USER" /opt/dcl-lab
git clone https://github.com/therealnoof/dcl-sslo-lab.git /opt/dcl-lab
cd /opt/dcl-lab
python3 -m venv .venv && source .venv/bin/activate
pip install fastapi "uvicorn[standard]" python-multipart     # the repo server needs only these

./make_certs.sh <REPO_NAME>                                  # creates certs/repo.crt + repo.key
sudo cp systemd/dcl-repo.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now dcl-repo
sudo ufw allow 443/tcp                                       # if ufw is on
```

### ✅ Check 2 — the repo accepts uploads directly

From Ubuntu B itself (this bypasses SSLO on purpose):

```bash
curl -sk -F "file=@sample_corpus/unclassified_01.txt" https://localhost/upload
```

Expected: JSON with `"stored":"unclassified_01.txt"` and
`"x_data_class":"(no tag - classifier bypassed?)"`. That "no tag" text is correct here, because
this upload did not cross SSLO.

---

## Phase 3 — BIG-IP SSLO

Field names below follow SSLO Guided Configuration; they vary a little by version. Work through
the wizard in this order.

### 3.1 Networking (before the wizard)

- VLANs and self IPs for the client side (`SSLO_CLIENT_SELF` on `CLIENT_NET`), the outbound side
  (`OUTBOUND_NET`) and a path to `SERVICE_NET`.
- A route or gateway so SSLO can reach `REPO_IP` (egress) and `CLASSIFIER_IP` (ICAP).

### 3.2 Guided Configuration

1. **Topology Properties:** L3 Outbound. Protocol: TCP. IP family: IPv4.
2. **SSL Configuration**
   - Client-side: choose the **CA certificate and key** SSLO uses to forge server certificates.
     Note which one. You export it to the clients in Phase 4.
   - Server-side: for the lab, set expired/untrusted certificate response control to **ignore**,
     because the repo uses a self-signed cert. (Production: import `certs/repo.crt` into the
     trusted CA bundle instead.)
3. **Services List → Add Service → ICAP**
   - ICAP device: `CLASSIFIER_IP`, port `1344`
   - Request modification URI: `/reqmod`
   - Response modification URI: `/respmod`
   - Preview max length: `4096`
   - HTTP version: 1.1
   - Service down action: **Ignore** (fail open) for the demo. Use **Reset/Drop** if you want to
     show fail-closed.
   - If your version has an ICAP policy option, limit ICAP to requests with a body (POST, PUT).
     This is optional; the classifier answers 204 to empty requests quickly anyway.
4. **Service Chain List → Add:** name `dcl_chain`, containing the ICAP service.
5. **Security Policy**
   - Add a rule: destination address `REPO_IP` (or the SNI / host `REPO_NAME`).
     Action **Allow**, SSL Forward Proxy action **Intercept**, service chain `dcl_chain`.
   - Leave the default rule as it is (bypass or intercept without a chain).
6. **Interception Rule:** ingress VLAN = client VLAN.
7. **Egress Setting:** gateway toward `OUTBOUND_NET`. Use SNAT (automap) unless the repo routes
   back via SSLO.
8. **Log Settings:** defaults are fine.
9. **Summary → Deploy.**

### ✅ Check 3 — SSLO sees the classifier

- In the SSLO dashboard or under **Local Traffic → Pools**, the ICAP service pool/monitor is **green**.
  The classifier answers the OPTIONS health check.
- On Ubuntu A, `journalctl -u dcl-icap -f` shows connections from an SSLO self IP.

If the monitor is red, see Troubleshooting.

---

## Phase 4 — Clients

### 4.1 Export the SSLO signing CA

On the BIG-IP: **System → Certificate Management → Traffic Certificate Management → SSL
Certificate List**, open the CA chosen in 3.2, and export the **certificate** (not the key).
Save it as `sslo-ca.crt`.

### 4.2 Windows client

In an **Administrator** PowerShell:

```powershell
certutil -addstore -f Root C:\lab\sslo-ca.crt
Add-Content C:\Windows\System32\drivers\etc\hosts "<REPO_IP>  <REPO_NAME>"
route print     # the default route must point at SSLO_CLIENT_SELF
```

Copy the `sample_corpus` folder and `clients\Send-Docs.ps1` to `C:\lab\` (or clone the repo).

### 4.3 Ubuntu client (optional)

```bash
sudo cp sslo-ca.crt /usr/local/share/ca-certificates/sslo-ca.crt
sudo update-ca-certificates
echo "<REPO_IP>  <REPO_NAME>" | sudo tee -a /etc/hosts
ip route        # default via SSLO_CLIENT_SELF
```

### ✅ Check 4 — end to end through SSLO

From the Windows client:

```powershell
curl.exe -s -F "file=@C:\lab\sample_corpus\unclassified_01.txt" https://<REPO_NAME>/upload
curl.exe -s -o NUL -w "%{http_code}" -F "file=@C:\lab\sample_corpus\secret_02.docx" https://<REPO_NAME>/upload
```

Expected:

1. The first command returns JSON with `"x_data_class":"UNCLASSIFIED"`. The tag was added in
   flight, so the upload went client → SSLO → ICAP → repo.
2. The second prints `403`.
3. Both appear on the dashboard (`http://<CLASSIFIER_IP>:8090`) with the user/client IP.
4. In a browser, `https://<REPO_NAME>` opens **without a certificate warning**, and the
   certificate's issuer is the SSLO CA.

---

## Phase 5 — Demo day

### Reset (5 minutes before)

```bash
# Ubuntu A
: > /opt/dcl-lab/logs/events.jsonl && sudo systemctl restart dcl-icap
# Ubuntu B
sudo systemctl stop dcl-repo && rm -f /opt/dcl-lab/repo_store/* && sudo systemctl start dcl-repo
```

### Screens

1. Dashboard: `http://<CLASSIFIER_IP>:8090`
2. Repo page: `https://<REPO_NAME>`
3. Windows PowerShell in `C:\lab`

### Run

```powershell
.\Send-Docs.ps1 -Repo https://<REPO_NAME> -Folder .\sample_corpus -Pause 2
```

Then follow the talk track in [ARCHITECTURE.md → Demo script](ARCHITECTURE.md#demo-script-10-minutes).

---

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| ICAP service monitor red in SSLO | No route from SSLO to `CLASSIFIER_IP`, ufw blocking 1344, or service not running | `systemctl status dcl-icap`; `sudo ufw status`; from the BIG-IP bash shell, `nc -vz <CLASSIFIER_IP> 1344` |
| Client gets a certificate warning | SSLO CA not trusted on the client | Redo 4.2 / 4.3; restart the browser |
| Upload works but repo shows "no tag" | Traffic not matching the security policy rule, so it bypassed the ICAP chain | Check the rule matches `REPO_IP`/`REPO_NAME` and uses `dcl_chain`; confirm the client route goes via SSLO |
| SECRET docs are allowed | Same as above, or `block_at_or_above` changed in `config.yaml` | Check the dashboard: if the file isn't listed, ICAP never saw it |
| Uploads hang or time out on images/scans | OCR takes about 1 s per page; ICAP timeout too short, or CPU starved | Raise the ICAP service timeout in SSLO; give Ubuntu A 4+ vCPUs |
| Everything allowed while the classifier is stopped | Service down action is Ignore (fail open) | Expected. Set it to Reset/Drop to demo fail-closed |
| `semantic layer disabled` in the ICAP log | Model not cached, or sentence-transformers missing | Redo 1.3; the service still runs in markings-only mode |
| Dashboard empty | Dashboard started from a different folder than the ICAP service | Both must run in `/opt/dcl-lab` (the systemd files do this) |
| No user name in logs | SSLO isn't sending `X-Authenticated-User` | Expected without an identity integration; correlate with SSLO logs, or add an access profile |

### Useful commands

```bash
journalctl -u dcl-icap -f                     # live ICAP decisions
tail -f /opt/dcl-lab/logs/events.jsonl | jq . # raw event records (apt install jq)
sudo ss -ltnp | grep -E '1344|8090|443'       # are the services listening?
```
