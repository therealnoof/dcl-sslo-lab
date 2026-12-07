# Deployment Guide — AI-Assisted Data Classification with SSLO (UDF)

Step-by-step build of the SSLO + ICAP classifier demo in UDF. Do the phases in
order. Each phase ends with a check, so if something breaks you know which
layer it is in. For the design behind this, see [ARCHITECTURE.md](ARCHITECTURE.md).

**Time:** about 2 hours the first time, most of it in SSLO.

**Root or not, it doesn't matter.** You can run every command below as root or with
`sudo`. The install script creates a dedicated `dcl` system account (no login shell),
gives it `/opt/dcl-lab`, and runs every service as `dcl`, never as root.

---

## Phase 0 — Plan the addresses

Fill this in for your UDF blueprint before you start. The values shown are
**examples only**; every command below uses these placeholder names.

| Name used in this guide | This UDF blueprint | Your value |
| --- | --- | --- |
| `CLIENT_NET` (client VLAN, BIG-IP `external`) | 10.1.20.0/24 | |
| `SSLO_CLIENT_SELF` (BIG-IP self IP on the client VLAN) | 10.1.20.10 | |
| `SERVICE_NET` (ICAP network, BIG-IP `classifier` VLAN) | 10.1.30.0/24 | |
| `SSLO_SERVICE_SELF` | 10.1.30.10 | |
| `CLASSIFIER_IP` (Ubuntu A, second NIC) | 10.1.30.50 | |
| `OUTBOUND_NET` (egress VLAN toward the repo, BIG-IP `internal`) | 10.1.10.0/24 | |
| `SSLO_EGRESS_SELF` | 10.1.10.10 | |
| `REPO_IP` (Ubuntu B, second NIC) | 10.1.10.50 | |
| `REPO_NAME` | repo.lab.local | |
| Management network (UDF, not used for demo traffic) | 10.1.1.0/24 | |

Every VM also has a management NIC on 10.1.1.0/24. **Demo traffic must never use those
addresses**: the BIG-IP data plane can't reach the management network, and a client that
reaches the repo over management bypasses SSLO.

Rules that must hold:

- Clients reach `REPO_IP` **only through SSLO**. UDF routes between subnets through its own `.1`
  gateways, so add a specific route for `OUTBOUND_NET` via `SSLO_CLIENT_SELF` on each client
  (Phase 4). Don't change the client's default route; that would cut off RDP/SSH over management.
- SSLO egress uses **SNAT automap**, so the repo replies to `SSLO_EGRESS_SELF` on its own subnet
  instead of out its management default route.
- SSLO can reach `CLASSIFIER_IP:1344`.
- The repo is **HTTPS**. SSLO ICAP inspects HTTP; an SMB share is not handed to ICAP.

**Scaled-down option (one Ubuntu VM):** run the classifier and the repo on the same VM with two
NICs, one on `SERVICE_NET` and one on `OUTBOUND_NET`. Use `sudo ./deploy/install.sh all` in
place of the two separate installs.

---

## Phase 1 — Classifier host (Ubuntu A)

### 1.1 Get the code

```bash
sudo apt update && sudo apt install -y git
sudo git clone https://github.com/therealnoof/dcl-sslo-lab.git /opt/dcl-lab
cd /opt/dcl-lab
```

Already cloned (as root or anyone else)? Just `cd /opt/dcl-lab && sudo git pull`. The installer
fixes ownership, including a `.venv` you built by hand earlier.

### 1.2 Run the installer

```bash
sudo ./deploy/install.sh classifier
```

It installs Tesseract and Python packages, creates the `dcl` account, builds the virtual
environment as `dcl`, downloads the embedding model once (into `/var/lib/dcl`), and installs and
starts `dcl-icap` and `dcl-dashboard`. It picks the CPU-only PyTorch build unless it finds an
NVIDIA GPU. It ends by printing the status of both services:

```
  dcl-icap         active
  dcl-dashboard    active
```

Safe to re-run at any time, for example after a `git pull`.

### 1.3 A shortcut for running lab tools as `dcl`

Tools that write files (the corpus generator, the evaluator) should run as `dcl`, so the files
stay owned by the service account. Add this alias to your shell:

```bash
alias dcl='sudo -u dcl -H env HOME=/var/lib/dcl /opt/dcl-lab/.venv/bin/python'
```

### 1.4 Check the code, build the corpus, calibrate

```bash
cd /opt/dcl-lab
dcl -m pytest -q -p no:cacheprovider       # expect: 16 passed
tesseract --version                        # expect: 4.1 or newer (22.04 ships 4.1.1, 24.04 ships 5.x)
dcl datagen/generate_corpus.py --out corpus --per-profile 10   # 90 docs + manifest.csv
dcl tools/evaluate.py --corpus corpus
```

Read the last lines of the evaluation report:

```
Label accuracy : 90/90
Action accuracy: 90/90
Expected flags raised: 20/20
Sensitive-minus-general margin  spillage docs: min +0.0xx ...
                                clean docs   : max -0.0xx ...
At spillage_margin=+0.000: caught 10/10 spillage docs, false alarms on 0/20 clean docs, 0 spillage flags on CUI/CONFIDENTIAL docs
```

How spillage works: a document is flagged when it is UNMARKED or UNCLASSIFIED, its top content
category is operations, intelligence or weapons_tech, and that score beats the `general` score
by at least `spillage_margin`. Small embedding models give bunched-up absolute scores, but the
ranking between categories is reliable, so the rule compares categories rather than using one
fixed cutoff.

The shipped default is `spillage_margin: 0.02` (calibrated in UDF: spillage min +0.056, clean max
-0.015). If the report says "Clean separation", keep it or set the suggested value (`sudo nano config.yaml`). If the ranges overlap, add seed sentences to
`examples/` for the categories being confused and re-run. If any `.png` or `.scan.pdf` file
shows a label mismatch, that's OCR; note the file name.

Leave `spillage_action: log` for the demo unless you deliberately want spillage blocked.
Apply config changes with `sudo systemctl restart dcl-icap`.

### 1.5 Open the firewall (if ufw is on)

```bash
sudo ufw allow from <SERVICE_NET> to any port 1344 proto tcp   # ICAP from SSLO
sudo ufw allow 8090/tcp                                        # dashboard
```

### ✅ Check 1 — the classifier answers like an ICAP server

```bash
dcl tools/icap_client.py --host <CLASSIFIER_IP> --options
dcl tools/icap_client.py --host <CLASSIFIER_IP> sample_corpus/unclassified_01.txt sample_corpus/secret_02.docx
```

Expected:

```
ICAP/1.0 200 OK  ... Methods: REQMOD ...
unclassified_01.txt   ALLOW (forwarded) X-Data-Class: UNCLASSIFIED
secret_02.docx        BLOCK (403 page returned)
```

Open `http://<CLASSIFIER_IP>:8090`. Both files should appear on the dashboard.
Then clear the test entries so the demo starts clean:
`sudo truncate -s 0 /opt/dcl-lab/logs/events.jsonl`

---

## Phase 2 — Repository host (Ubuntu B)

```bash
sudo apt update && sudo apt install -y git
sudo git clone https://github.com/therealnoof/dcl-sslo-lab.git /opt/dcl-lab
cd /opt/dcl-lab
sudo ./deploy/install.sh repo <REPO_NAME>
sudo ufw allow 443/tcp                                       # if ufw is on
```

The installer creates the `dcl` account, a self-signed certificate for `<REPO_NAME>`, and the
`dcl-repo` service. The service binds port 443 as `dcl` through a systemd capability, not as root.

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
- SSL Orchestrator provisioned: `tmsh list sys provision sslo one-line` shows `level nominal`.

### ✅ Check 2.5 — the BIG-IP data plane reaches both servers

From the BIG-IP bash shell, before the wizard:

```bash
nc -vz <CLASSIFIER_IP> 1344                                   # ICAP: succeeded / open
curl -sk -o /dev/null -w "%{http_code}\n" https://<REPO_IP>/  # repo: 200
```

If `nc` fails, check ufw on the classifier and that you used its service-side IP, not 10.1.1.x.

### 3.2 Guided Configuration

1. **Topology Properties:** L3 Outbound, **transparent proxy**. Protocol: TCP. IP family: IPv4.
   There is no VIP for clients in this mode; they send traffic to the repo itself and SSLO intercepts it.
2. **SSL Configuration**
   - Client-side: choose the **CA certificate and key** SSLO uses to forge server certificates.
     **Don't use `/Common/default.crt`**: it's the device's self-signed certificate, not a CA, so
     clients reject the certificates SSLO issues even after trusting it. Create a lab CA instead
     (on any Ubuntu host with OpenSSL 3):

     ```bash
     openssl req -x509 -newkey rsa:2048 -sha256 -days 825 -nodes \
       -keyout /tmp/dcl-sslo-ca.key -out /tmp/dcl-sslo-ca.crt \
       -subj "/CN=DCL Lab SSLO CA/O=F5 Lab" \
       -addext "basicConstraints=critical,CA:TRUE" \
       -addext "keyUsage=critical,keyCertSign,cRLSign"
     ```

     Import the key and certificate on the BIG-IP as `dcl-sslo-ca` (**System → Certificate
     Management → SSL Certificate List → Import**, Paste Text), select them here, then delete
     `/tmp/dcl-sslo-ca.key`. The certificate (`dcl-sslo-ca.crt`) is what clients trust in Phase 4.
   - Server-side: **make SSLO trust the repo's internal CA.** `make_certs.sh` (run by the repo
     installer) issues the repo's server certificate from a small internal CA, like an agency PKI.
     Import `/opt/dcl-lab/certs/internal-ca.crt` from Ubuntu B as `dcl-repo-ca` (**System →
     Certificate Management → SSL Certificate List → Import**, Certificate, Paste Text) and select
     it as the server-side **CA Bundle**. Keep **Untrusted Certificate Response Control = drop**.

     Why a CA-issued certificate? Two self-signed variants both fail in SSLO: a self-signed cert
     marked `CA:TRUE` is trusted, but client-side forging then stalls about 5 s and resets; a
     self-signed `CA:FALSE` cert is refused with `unable to get local issuer certificate`. And with
     the untrusted response set to "ignore", SSLO signs the client's certificate with a deliberately
     untrusted `CN=Unknown CA`, so browsers keep warning.
3. **Services List → Add Service → ICAP**
   - ICAP device: `CLASSIFIER_IP`, port `1344` (the classifier's service-side address, never its
     management address). If asked for a network, use the existing VLAN/self on `SERVICE_NET`.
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
6. **Interception Rule:** ingress VLAN = client VLAN. Source `0.0.0.0/0` (or `CLIENT_NET`),
   **destination `0.0.0.0/0`** (or `REPO_IP/32`), port any (or 443). The destination field means
   "which destinations to intercept", **not** a listener address: setting it to a single address
   such as `10.1.20.20` leaves the repo traffic unmatched (tcpdump shows an empty `lis=`).
7. **Egress Setting:** egress VLAN = the one on `OUTBOUND_NET`, **SNAT automap**. The gateway can be
   the default route when the repo is directly connected (as in this blueprint); if your version
   requires a gateway pool, use the UDF gateway on that subnet (here 10.1.10.1).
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

Use the CA certificate from 3.2 (`dcl-sslo-ca.crt`), **not** `ca-bundle.crt` (that's the BIG-IP's
public root bundle) and not `default.crt`. To print it from the BIG-IP:

```bash
tmsh list ltm profile client-ssl recursive | grep -B3 -A1 "usage CA"     # which CA SSLO signs with
D=/config/filestore/files_d/Common_d/certificate_d
cat "$D/$(ls $D | grep -i dcl-sslo-ca | tail -1)"                          # print it
```

Or simply `cat /tmp/dcl-sslo-ca.crt` on the host where you created it.

Save the PEM text as `sslo-ca.crt` on each client.

### 4.2 Windows client

Run these in an **elevated** PowerShell (right-click → **Run as administrator**). Being logged in
as Administrator isn't enough: without elevation the route and hosts changes fail or silently
don't apply.

**Get the lab files** (the repo is public; no git needed):

```powershell
mkdir C:\lab -Force | Out-Null
curl.exe -L -o C:\lab\dcl.zip https://github.com/therealnoof/dcl-sslo-lab/archive/refs/heads/main.zip
Expand-Archive C:\lab\dcl.zip -DestinationPath C:\lab -Force
Rename-Item C:\lab\dcl-sslo-lab-main C:\lab\dcl-lab
```

The sample documents are then in `C:\lab\dcl-lab\sample_corpus\`. (Red `NativeCommandError`
text from `curl.exe` is just its progress output.)

**Trust the signing CA, add the hosts entry and the route:**

```powershell
certutil -addstore -f Root C:\lab\sslo-ca.crt          # must report your lab CA's name
Add-Content C:\Windows\System32\drivers\etc\hosts "<REPO_IP>  <REPO_NAME>"
ipconfig /flushdns
route -p add <OUTBOUND_NET address> mask 255.255.255.0 <SSLO_CLIENT_SELF>
#   this blueprint: route -p add 10.1.10.0 mask 255.255.255.0 10.1.20.10
#   (New-NetRoute -PolicyStore PersistentStore fails on its own; route -p is simpler)
```

**Prove the path goes through SSLO.** `tracert` is misleading here (the BIG-IP may not show as a
hop), so check the source address instead:

```powershell
Test-NetConnection <REPO_NAME> -Port 443 | Select-Object SourceAddress, TcpTestSucceeded
```

`SourceAddress` must be the client's data-plane IP (here 10.1.20.50), **not** its management
address (10.1.1.x). A management source means the upload would bypass SSLO.

**Browser:** use Chrome, or Edge if present. On Windows Server with only Internet Explorer, turn off
IE Enhanced Security Configuration (Server Manager → Local Server) and allow file downloads in
the Internet zone; Chrome avoids both.

### 4.3 Ubuntu client (optional)

```bash
sudo cp sslo-ca.crt /usr/local/share/ca-certificates/sslo-ca.crt
sudo update-ca-certificates
echo "<REPO_IP>  <REPO_NAME>" | sudo tee -a /etc/hosts
sudo ip route add <OUTBOUND_NET> via <SSLO_CLIENT_SELF>   # e.g. 10.1.10.0/24 via 10.1.20.10 (add to netplan to persist)
ip route get <REPO_IP>                                    # must say "via SSLO_CLIENT_SELF"
```

### ✅ Check 4 — end to end through SSLO

First confirm which CA signed the certificate the client receives:

```powershell
$tcp = New-Object Net.Sockets.TcpClient('<REPO_NAME>',443)
$ssl = New-Object Net.Security.SslStream($tcp.GetStream(), $false, {$true})
$ssl.AuthenticateAsClient('<REPO_NAME>'); $ssl.RemoteCertificate.Issuer; $tcp.Close()
```

It must be your lab signing CA (for example `CN=DCL Lab SSLO CA, O=F5 Lab`). `CN=Unknown CA` means SSLO couldn't
validate the repo's certificate (see Troubleshooting).

From the Windows client:

```powershell
curl.exe -s --ssl-no-revoke -F "file=@C:\lab\dcl-lab\sample_corpus\unclassified_01.txt" https://<REPO_NAME>/upload
curl.exe -s --ssl-no-revoke -o NUL -w "%{http_code}" -F "file=@C:\lab\dcl-lab\sample_corpus\secret_02.docx" https://<REPO_NAME>/upload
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
sudo truncate -s 0 /opt/dcl-lab/logs/events.jsonl && sudo systemctl restart dcl-icap
# BIG-IP: make sure troubleshooting logging is off
tmsh modify sys db tm.rstcause.log value disable
tmsh modify sys db log.ssl.level value Warning
# Ubuntu B
sudo systemctl stop dcl-repo && sudo find /opt/dcl-lab/repo_store -type f -delete && sudo systemctl start dcl-repo
```

### Screens

1. Dashboard: `http://<CLASSIFIER_IP>:8090`
2. Repo upload page: `https://<REPO_NAME>`. After an upload you see the result page (tag) or the classifier's block page, then return to the upload page. The list updates itself every 3 s, including uploads from `Send-Docs.ps1`. Optional second screen: `https://<REPO_NAME>/received`
3. Windows PowerShell in `C:\lab`

### Run

```powershell
cd C:\lab\dcl-lab
.\clients\Send-Docs.ps1 -Repo https://<REPO_NAME> -Folder .\sample_corpus -Pause 2
```

Validated in UDF: with the internal-CA repo certificate trusted server-side and the lab signing CA trusted on Windows, the client sees issuer `CN=DCL Lab SSLO CA 2` and no warnings. If the client doesn't trust the certificate SSLO presents yet, add `-Insecure` (curl `-k`).
Classification, tagging and blocking work the same; only the Windows certificate check is skipped.
In IE, click **Continue to this website** once.

Then follow the talk track in [ARCHITECTURE.md → Demo script](ARCHITECTURE.md#demo-script-10-minutes).

---

## Updating

```bash
cd /opt/dcl-lab && sudo git pull && sudo ./deploy/install.sh classifier   # or: repo / all
```

---

## Troubleshooting

Background on each of these, from the first UDF build: [LESSONS-LEARNED.md](LESSONS-LEARNED.md).

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| ICAP service monitor red in SSLO | No route from SSLO to `CLASSIFIER_IP`, ufw blocking 1344, or service not running | `systemctl status dcl-icap`; `sudo ufw status`; from the BIG-IP bash shell, `nc -vz <CLASSIFIER_IP> 1344` |
| `dcl-icap` fails with "Permission denied" on `logs/` | Files created as root after the install | Re-run `sudo ./deploy/install.sh classifier` (it resets ownership), and use the `dcl` alias for lab tools |
| `curl` shows `Recv failure: Connection was reset` during the TLS handshake (even with `-k`) | SSLO's server-side check rejected the repo certificate. Confirm with `tmsh modify sys db tm.rstcause.log value enable` and a tcpdump: the RST shows `SSL error (unknown_ca(48))` | Import `certs/internal-ca.crt` as the server-side CA bundle (Phase 3.2) and redeploy |
| Client sees certificate issuer `CN=Unknown CA` (`SEC_E_UNTRUSTED_ROOT` even with the lab CA trusted) | Server-side validation failed and the untrusted response is "ignore", so SSLO signs with a deliberately untrusted CA | Trust `certs/internal-ca.crt` in the server-side CA bundle. `grep -i "Peer cert verify" /var/log/ltm` gives the exact reason. Check the issuer with the PowerShell `SslStream` snippet in Phase 4 |
| `tcpdump` shows the SYN arriving with an empty `lis=` | No SSLO interception virtual matched: topology not deployed, wrong ingress VLAN, or the interception rule's destination was set to a single address | Interception rule destination `0.0.0.0/0` (or the repo IP), ingress VLAN = client VLAN; redeploy and check `tmsh list ltm virtual one-line \| grep sslo` |
| Works with `curl -k`, fails without it, even after importing a CA | Wrong certificate imported (for example `ca-bundle.crt`), or SSLO signs with `default.crt`, which isn't a CA | Create and use a real lab CA (Phase 3.2), import that certificate with `certutil` (Phase 4) |
| Client handshake stalls ~5 s, then resets with `rst_cause="cl side error (No error)"`; the server side completes | SSLO trusts a **self-signed** repo certificate marked `CA:TRUE` (what a plain `openssl req -x509` creates) and can't forge the client certificate from it. Root cause found in UDF; the custom signing CA was not the problem | Use the internal-CA-issued repo certificate from `make_certs.sh` and trust `internal-ca.crt` server-side (Phase 3.2) |
| `/var/log/ltm` shows `unable to get local issuer certificate` for `CN=repo.lab.local` | SSLO trusts a self-signed `CA:FALSE` server cert, which it can't use as its own root, or the repo cert predates the internal-CA script | On Ubuntu B: `git pull`, `sudo rm certs/repo.crt certs/repo.key`, `sudo ./deploy/install.sh repo <REPO_NAME>`; import `certs/internal-ca.crt` as the server-side CA bundle; deploy |
| Windows `curl` returns `000` with a trusted CA; `-v` shows `CRYPT_E_NO_REVOCATION_CHECK` | SSLO-issued certificates list no revocation server, and Windows curl checks revocation by default | Add `--ssl-no-revoke` (`Send-Docs.ps1` does this by default). Browsers soft-fail this check |
| Client gets a certificate warning | SSLO CA not trusted on the client | Redo 4.2 / 4.3; restart the browser |
| Upload works but repo shows "no tag" | Client reached the repo without crossing SSLO (UDF gateway or management path), or the security policy rule didn't match | `tracert -d <REPO_IP>` from the client: first hop must be `SSLO_CLIENT_SELF`; hosts file must point `REPO_NAME` at the data-plane `REPO_IP`; check the rule uses `dcl_chain` |
| SECRET docs are allowed | Same as above, or `block_at_or_above` changed in `config.yaml` | Check the dashboard: if the file isn't listed, ICAP never saw it |
| Browser upload hangs, then the same file appears many times | Classification slower than the client waits; the browser re-sends the POST | `journalctl -u dcl-icap -f` shows `extract` vs `content` ms per file. Give Ubuntu A more vCPUs, or lower OCR load; duplicate protection (`icap.dedupe_seconds`) stops the re-sends from piling up |
| Uploads hang or time out on images/scans | OCR takes about 1 s per page; ICAP timeout too short, or CPU starved | Raise the ICAP service timeout in SSLO; give Ubuntu A 4+ vCPUs |
| Everything allowed while the classifier is stopped | Service down action is Ignore (fail open) | Expected. Set it to Reset/Drop to demo fail-closed |
| `semantic layer disabled` in the ICAP log | Model not cached (installer warned), or sentence-transformers missing | Re-run the installer with internet access; the service still runs in markings-only mode |
| `git pull` says "dubious ownership" | Older git, or install script not run yet | Run `sudo git config --system --add safe.directory /opt/dcl-lab` |
| No user name in logs | SSLO isn't sending `X-Authenticated-User` | Expected without an identity integration; correlate with SSLO logs, or add an access profile |

### Useful commands

```bash
journalctl -u dcl-icap -f                     # live ICAP decisions
tail -f /opt/dcl-lab/logs/events.jsonl | jq . # raw event records (apt install jq)
sudo ss -ltnp | grep -E '1344|8090|443'       # are the services listening?
```
