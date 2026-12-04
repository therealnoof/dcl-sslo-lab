# AI-Assisted Data Classification with SSLO

*Internal short name: `dcl` (service names, paths, the `dcl` account).*

Classify documents as they cross the network, log the label, tag allowed
uploads with `X-Data-Class`, and block SECRET and above.

```
Client (Windows/Ubuntu) --HTTPS--> BIG-IP SSLO --HTTPS--> Repo server
                                      |  decrypted HTTP
                                      v  ICAP REQMOD :1344
                               Classifier (this repo)
                     markings parser + OCR + semantic layer
                     -> 204 allow / 200 + X-Data-Class tag / 403 block
                     -> logs/events.jsonl + syslog -> dashboard :8090
```

**All sample documents are synthetic and fictional.** Each one carries a footer saying so.

- **Deploying it?** Start with [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md): step-by-step UDF build with a check after each phase.
- **Design and rationale:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
- **What broke during the first UDF build, and why:** [docs/LESSONS-LEARNED.md](docs/LESSONS-LEARNED.md).

## Quick start

Run as root or with sudo. The installer creates a `dcl` service account and runs
everything as that account, never as root.

```bash
sudo git clone https://github.com/therealnoof/dcl-sslo-lab.git /opt/dcl-lab && cd /opt/dcl-lab

sudo ./deploy/install.sh classifier            # Ubuntu A: ICAP :1344 + dashboard :8090
sudo ./deploy/install.sh repo repo.lab.local   # Ubuntu B: HTTPS repository :443
sudo ./deploy/install.sh all  repo.lab.local   # or everything on one VM

# Run lab tools as the service account so files keep the right owner:
alias dcl='sudo -u dcl -H env HOME=/var/lib/dcl /opt/dcl-lab/.venv/bin/python'
dcl -m pytest -q -p no:cacheprovider                     # 16 tests
dcl datagen/generate_corpus.py --out corpus --per-profile 10
dcl tools/evaluate.py --corpus corpus                     # accuracy + spillage_margin report
dcl tools/icap_client.py sample_corpus/secret_01.txt      # simulate SSLO before wiring BIG-IP
```

## Clients

- Ubuntu: `clients/send_docs.sh https://repo.lab.local corpus 2`
- Windows: `.\clients\Send-Docs.ps1 -Repo https://repo.lab.local -Folder .\corpus -Pause 2`

Both clients must trust the SSLO signing CA.

## Files

| Path | Purpose |
| --- | --- |
| `icap_server.py` | ICAP server (OPTIONS, REQMOD, RESPMOD, preview, 204/tag/403) |
| `dcl/markings.py` | Banner, portion mark, authority block and CUI block parser |
| `dcl/extract.py` | multipart/raw body split; txt, docx, pdf, OCR for images and scans |
| `dcl/semantic.py` | Embedding-based content categories (spillage second opinion) |
| `dcl/engine.py` | Combines the layers and applies `config.yaml` policy |
| `dcl/eventlog.py` | JSONL + optional syslog to SIEM |
| `examples/*.txt` | Seed sentences per content category |
| `datagen/generate_corpus.py` | Synthetic labeled documents + `manifest.csv` ground truth |
| `tools/evaluate.py` | Accuracy and threshold report against the manifest |
| `tools/icap_client.py` | SSLO simulator for testing |
| `dashboard.py` | Live decisions view |
| `repo_server.py` | HTTPS upload target that records the in-flight tag |
| `deploy/install.sh` | Installer: dcl service account, venv, model download, systemd units (re-runnable) |
| `systemd/*.service` | Service units (run as `dcl`) |
