# DCL Lab — Data Classification in Flight (SSLO + ICAP)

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

## Quick start on the Ubuntu classifier host

```bash
sudo apt update && sudo apt install -y python3-venv tesseract-ocr
python3 -m venv .venv && source .venv/bin/activate
pip install torch --index-url https://download.pytorch.org/whl/cpu   # CPU-only host
pip install -r requirements.txt

python -m pytest -q                                   # 16 tests, no model download
python datagen/generate_corpus.py --out corpus --per-profile 10
python tools/evaluate.py --corpus corpus              # downloads bge-small on first run
python icap_server.py --config config.yaml            # ICAP on :1344
uvicorn dashboard:app --host 0.0.0.0 --port 8090      # in a second shell
python tools/icap_client.py corpus/secret_01.txt      # simulate SSLO before wiring BIG-IP
```

## Repo server (the upload target, behind SSLO)

```bash
./make_certs.sh repo.lab.local
sudo .venv/bin/uvicorn repo_server:app --host 0.0.0.0 --port 443 \
     --ssl-keyfile certs/repo.key --ssl-certfile certs/repo.crt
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
| `systemd/*.service` | Run as services |
