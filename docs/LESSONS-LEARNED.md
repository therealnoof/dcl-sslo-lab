# Lessons Learned — AI-Assisted Data Classification with SSLO, UDF bring-up (Dec 3 2026)

What broke while building this lab in UDF (BIG-IP SSLO, L3 outbound, transparent proxy),
how each problem showed up, how it was found, and what changed in the repo. The fixes are
already in the code, installer and [DEPLOYMENT.md](DEPLOYMENT.md); this page explains why.

Final validated state: Windows client → SSLO (decrypt) → ICAP classifier → SSLO
(re-encrypt) → repo, with trusted TLS on both sides. UNCLASSIFIED/CUI/CONFIDENTIAL uploads
are tagged with `X-Data-Class`; SECRET, TOP SECRET and mismarked documents are blocked with
a 403; the browser upload page and `Send-Docs.ps1` both work.

## Summary

| # | Area | Symptom | Root cause | Fix |
| --- | --- | --- | --- | --- |
| 1 | Install | Services couldn't write logs when installed as root | Service units ran as `ubuntu`, files owned by root | `deploy/install.sh` creates a `dcl` service account and owns `/opt/dcl-lab` |
| 2 | Install | "Connection refused" right after a successful install | ICAP loads PyTorch and the model before opening port 1344 (10–30 s) | Installer waits for the port before reporting success |
| 3 | Classifier | Spillage flags overlapped; CUI-marked docs flagged | Small embedding models give bunched absolute scores; CUI was treated as "marked low" | Relative rule (top category vs `general`, `spillage_margin`), only on UNMARKED/UNCLASSIFIED |
| 4 | Network | Uploads reached the repo with **no tag** | UDF routes between subnets through its own `.1` gateways; the client bypassed SSLO, and the management NIC also reached the repo | Client route for the repo subnet via the SSLO self IP; hosts entry to the data-plane IP |
| 5 | SSLO | SYNs reached the BIG-IP but nothing answered (`lis=` empty) | Interception rule destination set to a single address (`10.1.20.20`) | Destination `0.0.0.0/0` (or the repo IP) on the client VLAN |
| 6 | SSLO / TLS | Reset with `SSL error (unknown_ca(48))` | Server-side validation rejected the repo's self-signed cert | Trust the repo's issuer server-side (see 7–9) |
| 7 | SSLO / TLS | Client cert issuer `CN=Unknown CA`; browser warning loop | Untrusted response "ignore" makes SSLO sign with a deliberately untrusted CA | Don't rely on "ignore"; make the repo cert trusted |
| 8 | SSLO / TLS | Client handshake stalled ~5 s, then `cl side error` | SSLO trusted a self-signed repo cert marked **CA:TRUE** and couldn't forge from it | Repo cert issued by an internal CA as a CA:FALSE leaf (`make_certs.sh`) |
| 9 | SSLO / TLS | `unable to get local issuer certificate` | Self-signed **CA:FALSE** cert can't act as its own trust anchor in SSLO | Same as 8: SSLO trusts `internal-ca.crt` |
| 10 | Client TLS | Lab CA trusted, `curl` still `000` | `default.crt` isn't a CA, and `ca-bundle.crt` is the public root bundle | Dedicated lab signing CA with `CA:TRUE` |
| 11 | Client TLS | Uploads `000` even with trust correct | Windows curl checks revocation; SSLO-issued certs have no CRL/OCSP URL | `--ssl-no-revoke` (default in `Send-Docs.ps1`) |
| 12 | ICAP | Browser page blank; uploads logged twice | Server answered `204` after the full body without `Allow: 204` (RFC 3507 violation); RESPMOD also classified every reply | 204 only when permitted; RESPMOD not scanned unless `respmod_scan: true` |
| 13 | Repo page | Picked file "doesn't stick" about half the time | The upload page auto-refreshed every 3 s, clearing the file input | Uploads stay a plain form post; JavaScript only redraws the list from `/api/received` (no-store, so IE doesn't cache it). A background XMLHttpRequest upload was tried and dropped: in IE11 through SSLO it re-sent the same POST repeatedly |
| 14 | ICAP / performance | Browser upload "hangs and loops"; same file stored ~10 times; ICAP log shows ~45 s per file | A slow classification (OCR + content model on CPU) outlasted the client/SSLO wait; the browser re-sent the POST, and parallel copies competed for CPU, making each slower (snowball) | Duplicate protection (same file reuses the in-flight/recent result), at most `icap.workers` classifications at once, thread limits for Tesseract (`OMP_THREAD_LIMIT=1`) and PyTorch, per-file `extract_ms` / `content_ms` in the log |


## Details worth remembering

### Network (4, 5)

- In UDF every VM has a management NIC on 10.1.1.0/24 and the UDF fabric routes between data
  subnets. A client will happily reach the server **around** the BIG-IP. Always prove the path
  from the client with `Test-NetConnection <repo> -Port 443` and check `SourceAddress` is the
  client's data-plane IP, not management. `tracert` is misleading here: the BIG-IP may not show
  as a hop.
- Don't change the client's default route (you'll lose RDP over management). Add a specific
  route for the server subnet via the SSLO self IP.
- SNAT automap on egress keeps return traffic symmetric even though the dual-homed repo prefers
  its management default route.
- In L3 outbound transparent mode there is no VIP. The interception rule's destination means
  "which destinations to intercept".

### The certificate chain (6–11)

Two separate trust relationships must both hold:

```
Windows ──trusts──▶ SSLO signing CA (client side)     "DCL Lab SSLO CA 2"  (CA:TRUE)
SSLO    ──trusts──▶ repo's issuer   (server side)     "DCL Lab Internal CA" (CA:TRUE)
                    repo serves a leaf cert            CN=repo.lab.local  (CA:FALSE, serverAuth, SAN)
```

- SSLO only signs the client's certificate with your CA when it **successfully validated** the
  server. Otherwise it either resets (untrusted = drop) or signs with `CN=Unknown CA`
  (untrusted = ignore), so the client keeps failing whatever you import on Windows.
- Self-signed server certs don't work in SSLO either way (8, 9). Use a CA-issued leaf, which is
  also how a real agency PKI looks.
- Confirm what the client actually receives before changing anything else:

  ```powershell
  $tcp = New-Object Net.Sockets.TcpClient('repo.lab.local',443)
  $ssl = New-Object Net.Security.SslStream($tcp.GetStream(), $false, {$true})
  $ssl.AuthenticateAsClient('repo.lab.local'); $ssl.RemoteCertificate.Issuer; $tcp.Close()
  ```

### Diagnostics that found the answers

| Tool | What it told us |
| --- | --- |
| `tcpdump -ni 0.0:nnn host <repo> and port 443` on the BIG-IP | Which VLAN, whether a virtual matched (`lis=`), whether SSLO opened the server side, and the `rst_cause` on resets. Don't pipe through `grep` (output is buffered); use `-l` or no filter |
| `tmsh modify sys db tm.rstcause.log value enable` | Reset reasons in `/var/log/ltm` and in the RST packets. Turn it off afterwards |
| `grep -i "Peer cert verify" /var/log/ltm` | Why server-side validation failed (`self signed certificate`, `unable to get local issuer certificate`) |
| `tmsh list ltm profile client-ssl recursive \| grep -B3 -A1 "usage CA"` | Which signing CA SSLO really uses (newer versions don't use `proxy-ca-cert`) |
| `journalctl -u dcl-icap -f` on the classifier | Whether ICAP saw the request, REQMOD vs RESPMOD, verdict and latency |
| `curl.exe -v` (no `-s`) on Windows | The actual TLS error (`SEC_E_UNTRUSTED_ROOT`, `CRYPT_E_NO_REVOCATION_CHECK`, reset) |

### Process

- Change one thing at a time and keep a known-good fallback. "Untrusted = ignore" plus
  `curl -k` proved the decrypt → ICAP → classify → repo pipeline early; the remaining work was
  only certificate trust, and it shouldn't have blocked the demo.
- Prove each leg in order, using the checks in the deployment guide: classifier alone (ICAP
  simulator), repo alone, BIG-IP reachability (`nc`, `curl` from the BIG-IP shell), then the
  client.
- Windows PowerShell quirks: run elevated for routes and hosts; `New-NetRoute -PolicyStore
  PersistentStore` fails on its own (use `route -p add`); ISE can't answer interactive prompts
  (`scp` hangs); red `NativeCommandError` text is just curl's progress output.

## Open items

- [ ] Confirm which ICAP identity headers this SSLO version sends (client IP, user) and add an
      access-profile integration if user names are wanted in the logs
- [ ] Decide whether to scan downloads (`respmod_scan: true`) for the production story
- [ ] Optional WebDAV support in `repo_server.py` so WinSCP (WebDAV mode) can be used as a client
