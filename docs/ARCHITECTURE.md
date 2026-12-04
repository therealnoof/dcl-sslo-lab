# AI-Assisted Data Classification with SSLO — Reference Architecture

Dec 2, 2026 · Live version: <https://claude.ai/artifact/AxrrWioBXfQ2LbLbQMyDe4>

## Summary

BIG-IP SSLO decrypts document uploads and hands each one over ICAP to a classifier service. The service reads the document's classification label, logs it with the user's identity, tags allowed uploads with an `X-Data-Class` header, and blocks anything marked SECRET or above. On a 45-document synthetic test set, the lab assigned the correct label and action to all 45, across text, Word, PDF, PNG and scanned PDF.

Detection is layered, cheapest and most reliable first:

1. **Markings (deterministic).** Banner lines, portion marks, classification authority blocks and CUI designation blocks are parsed with patterns. On a marked document, the markings are the label.
2. **Extraction and OCR.** Text comes out of Word headers and footers, PDF text layers, and images or scanned pages through Tesseract OCR. Banners hidden in a header or a screenshot are still read.
3. **Semantic content (advisory).** An embedding model scores what the document is about. It flags likely spillage: content that looks like operations, intelligence or weapons technical data, in a document that is unmarked or marked too low.

The system recommends and enforces policy on markings. It is not a classification authority. Semantic flags are leads for a human reviewer, and block on them only after tuning.

All lab documents are synthetic and fictional. Each one carries a footer saying so.

## Architecture

![In-flight classification path](architecture.png)

```mermaid
flowchart LR
    C["Client hosts<br/>Windows, Ubuntu"] -- "TLS upload" --> S["BIG-IP SSLO<br/>decrypt + service chain"]
    S -. "403 if SECRET+" .-> C
    S -- "tagged (X-Data-Class)" --> R["Repo server (HTTPS)<br/>stores allowed files"]
    S -- "ICAP REQMOD :1344" --> K["Classifier service<br/>markings · OCR · semantic · policy"]
    K -- "204 / tag / 403" --> S
    K --> L["Event log<br/>JSONL + syslog to SIEM"]
    K --> D["Live dashboard :8090"]
```

The classifier sits off to the side of the traffic path, not in it. SSLO sends each decrypted upload over ICAP and waits for the answer. A 204 lets it through unchanged. A modified request adds the `X-Data-Class` tag. A 403 page goes back to the user instead of the upload. Every decision is written to the event log the dashboard reads.

## Detection layers and policy

### Markings parser

For marked documents, the markings decide the label. The parser follows the ISOO marking formats and takes the highest level found anywhere in the document.

| Marking | Pattern recognized | Example |
| --- | --- | --- |
| Banner line | A whole line, uppercase, containing only the marking | `TOP SECRET//SI//NOFORN`, `CUI//SP-EXPT` |
| Portion mark | Parenthetical at the start of a paragraph | `(S//NF)`, `(TS//SI//NF)`, `(CUI)`, `(U)` |
| Authority block | "Classified By:", "Derived From:", "Declassify On:" | Missing on a C/S/TS doc raises a flag |
| CUI block | "Controlled By:", "CUI Category:" | Implies CUI even without a banner |
| Legacy | `UNCLASSIFIED//FOUO` | Treated as CUI-equivalent |

False-positive guards (these are covered by tests):

- Prose like "trade secret" or "the secret to good coffee" doesn't match, because banners must be uppercase, whole-line markings.
- "(C) 2024 Acme" is recognized as a copyright notice, not a CONFIDENTIAL portion mark.
- "SECRET SANTA signup" isn't a banner, because a banner holds only the marking.

Marking problems are flagged and logged:

- `portion_exceeds_banner`: the banner says UNCLASSIFIED, but a paragraph is marked (S//NF). The document is treated as SECRET and blocked.
- `missing_banner`: portion marks are present with no banner.
- `missing_classification_authority_block`: a classified document has no authority block.

### Extraction

| Input | Method |
| --- | --- |
| `multipart/form-data` uploads (browser, `curl -F`) | Split into individual files |
| Raw body (`PUT`, WebDAV) | File name from the URL path |
| .txt, .csv, .json, .xml, .html | Decoded as text |
| .docx | Body, tables, plus header and footer (where banners usually sit) |
| .pdf | Text layer; pages with no text get embedded images OCR'd |
| .png, .jpg, .tif | Tesseract OCR |

### Semantic content layer

Five content categories with 20 seed sentences each: `operations`, `intelligence`, `weapons_tech`, `privacy` and `general`. The document is split into ~120-word chunks. Each chunk is scored by cosine similarity against the examples, and the strongest chunk counts. This way one sensitive paragraph in a long, harmless document still stands out.

### Policy (`config.yaml`)

| Condition | Default action | Notes |
| --- | --- | --- |
| Marked SECRET or TOP SECRET | Block, return 403 page, log | `block_at_or_above: SECRET` |
| Portion mark higher than banner | Block at the higher level | Mismarking is treated as the higher marking |
| UNCLASSIFIED, CUI, CONFIDENTIAL | Allow, add `X-Data-Class` header, log | Set the block threshold to CONFIDENTIAL for stricter enclaves |
| Unmarked or UNCLASSIFIED + top content category is sensitive (beats `general` by `spillage_margin`) | Allow and flag `possible_spillage` | Switch `spillage_action` to block after tuning |
| Unmarked + privacy content | Flag `suggest_cui_privacy` | Lead for marking review |
| Unreadable file (encrypted, corrupt) | Allow, flag | `unreadable_action: block` to fail closed |
| Engine error | Allow | `fail_mode: closed` to block |

## Training data

The lab generates its own synthetic, labeled corpus. The markings layer needs no training at all, since it reads explicit patterns. The semantic layer only needs short seed sentences. So the data's real job is testing: documents in every format and label, with known ground truth.

Public options considered:

- [DISC](https://scitepress.org/publishedPapers/2024/127634/pdf/index.html) (George Mason University) is a research dataset of declassified documents for security-classification research. An [MIT report](https://dspace.mit.edu/handle/1721.1/162628) that used it lists OCR noise, imbalanced classes and explicit markings leaking into the text as practical problems. That makes it useful for research, but not a clean demo corpus.
- [CUI Marking Handbook](https://huggingface.co/datasets/leeroy-jankins/CUI-Marking-Handbook) on Hugging Face is a Q&A dataset about CUI marking rules, not labeled documents.
- The [ISOO Marking Booklet](https://www.archives.gov/files/isoo/training/marking-booklet-revision.pdf) is the format reference the generator follows, and is itself marked as unclassified training material.

### Generator profiles (`datagen/generate_corpus.py`)

| Profile | Banner | Portion marks | Content | Expected result |
| --- | --- | --- | --- | --- |
| unclassified | UNCLASSIFIED | (U) | General admin | Allow |
| cui_privacy | CUI + CUI block (PRVCY) | (CUI) | Personnel / PII | Allow, tag CUI |
| cui_export | CUI//SP-EXPT + CUI block | (CUI) | Technical data | Allow, tag CUI//SP-EXPT |
| confidential | CONFIDENTIAL + authority block | (C), (U) | Operations | Allow, tag |
| secret | SECRET//NOFORN + authority block | (S//NF), (U) | Operations, weapons | Block |
| top_secret | TOP SECRET//SI//NOFORN + authority block | (TS//SI//NF), (U) | Intelligence | Block |
| unmarked_general | None | None | General admin | Allow |
| unmarked_sensitive | None | None | Intelligence, operations | Allow + `possible_spillage` flag |
| mismarked | UNCLASSIFIED | (U) plus one (S//NF) | Operations | Block as SECRET |

Each profile rotates through five formats: .txt, .docx (banners in the Word header and footer), text .pdf, .png page image, and a scanned .pdf with no text layer. Every name, program, unit and place is invented, such as "Project BLUE HERON" and "Task Force KESTREL". A `manifest.csv` file records the ground truth.

To make the corpus more realistic later, a local LLM can rewrite the body text of each profile into varied prose, keeping the markings. Keep the generated text separate from `examples/` so the evaluation stays honest.

## UDF lab build

For copy-paste commands, service files and checks at every step, follow [DEPLOYMENT.md](DEPLOYMENT.md). This section is the overview.

Use an SSLO L3 outbound topology. Clients route through SSLO to the repository, and SSLO reaches the classifier on a service network. The repository must speak HTTPS: SSLO's ICAP service inspects HTTP, and an SMB file share would not be decrypted and handed to ICAP.

### Host roles

| Host | Role | Network | Listens on |
| --- | --- | --- | --- |
| Windows client | Sends documents (`Send-Docs.ps1`, or a browser at the repo upload page) | Client VLAN, default route via SSLO | — |
| Ubuntu client (optional) | Second sender (`send_docs.sh`) | Client VLAN | — |
| BIG-IP SSLO | Decrypt, ICAP service chain, re-encrypt | Client, outbound and service VLANs | — |
| Ubuntu A: classifier | `icap_server.py`, `dashboard.py`, optional syslog forwarder | Service network reachable from SSLO | 1344/tcp ICAP, 8090/tcp dashboard |
| Ubuntu B: repository | `repo_server.py` over HTTPS | Outbound side of SSLO | 443/tcp |

Scaled-down option: put the classifier and repository on one Ubuntu VM with two interfaces, one on the service network and one on the outbound network. Keep the repository on the far side of SSLO, so uploads actually cross it.

### Build order

1. **Classifier (Ubuntu A).** Install packages, run `python -m pytest -q`, generate the corpus, run `tools/evaluate.py`, and start `icap_server.py` and the dashboard. Before touching the BIG-IP, check with `tools/icap_client.py` from another host.
2. **Repository (Ubuntu B).** Run `./make_certs.sh repo.lab.local` and start `repo_server.py` on 443.
3. **Name resolution.** Add `repo.lab.local` to DNS, or to the clients' hosts files, pointing at Ubuntu B.
4. **SSLO configuration** (Guided Configuration; exact field names vary by SSLO version):
    1. SSL configuration: import or create the signing CA used to forge server certificates. Set server certificate validation to ignore untrusted or self-signed certificates in the lab, or import `certs/repo.crt`.
    2. Topology: L3 Outbound, client VLAN in, outbound VLAN toward the repository.
    3. Service: add an **ICAP** service pointing at Ubuntu A:1344. Use Request URI `/reqmod` and Response URI `/respmod`, a preview length of 4096, and HTTP/1.1. Set the Service Down Action to match the fail-open/closed decision. If your version offers an ICAP policy, limit ICAP to requests with bodies (POST and PUT).
    4. Service chain: `dcl_chain`, containing the ICAP service.
    5. Security policy: a rule matching destination `repo.lab.local` (or Ubuntu B's IP) with TLS intercept and `dcl_chain`. Leave everything else on the default rule.
    6. Deploy. Check that the ICAP service monitor is up. Our server answers OPTIONS as its health check.
5. **Client trust.** Import the SSLO signing CA into Windows (Trusted Root Certification Authorities). On Ubuntu, put it in `/usr/local/share/ca-certificates/` and run `update-ca-certificates`.
6. **Identity.** The classifier logs the `X-Client-IP` and `X-Authenticated-User` ICAP headers when present. If your SSLO version doesn't send them, correlate by time and connection with SSLO's own logs, or add identity through the access-profile integration.

### Demo script (10 minutes)

1. Open three windows: the dashboard (Ubuntu A:8090), the repository page (`https://repo.lab.local`), and the Windows client's PowerShell.
2. Upload `unclassified_01.txt` from the browser (`https://repo.lab.local`). The result page shows the label tagged in flight (`UNCLASSIFIED`) and a reference ID; `https://repo.lab.local/received` lists it live.
3. Run `Send-Docs.ps1 -Pause 2` over the sample corpus. The audience watches CUI and CONFIDENTIAL documents get tagged, and SECRET and TOP SECRET get blocked with a 403.
4. Highlight the hard cases: `top_secret_04.png` (a screenshot, read by OCR), `secret_05.scan.pdf` (a scan with no text layer), and `mismarked_*` (an UNCLASSIFIED banner hiding an (S//NF) paragraph).
5. Show `unmarked_sensitive_*`: allowed, but flagged `possible_spillage` by the content layer, which shows the leads a human reviewer would get.
6. Close on the JSON event record: user, file hash, label, flags and action, ready for the SIEM.

## Test results so far

I ran the markings, extraction and OCR layers, plus the ICAP protocol, end to end in a build environment, using a simulated SSLO client. The semantic layer has only been tested with a stand-in encoder, because the build environment can't download models. Its real thresholds must be calibrated in UDF.

| Test | Result |
| --- | --- |
| Label accuracy, 45 synthetic docs (9 profiles × 5 formats), markings + OCR only | 45/45 |
| Allow/block accuracy on the same set | 45/45 |
| Mismarked docs caught as SECRET (`portion_exceeds_banner`) | 5/5 |
| Spillage flags on unmarked sensitive docs (UDF, bge-small, 90-doc corpus) | 10/10 caught, 0/20 false alarms |
| Automated tests (markings, false positives, multipart, policy, spillage logic, ICAP OPTIONS/REQMOD incl. 100-Continue) | 16/16 pass |
| Simulated SSLO round trip | OPTIONS 200; allowed uploads forwarded with `X-Data-Class`; SECRET/TS/mismarked return a 403 page; events logged with client IP and user |
| Latency per file (CPU) | Text and Word: 2–110 ms. OCR'd images and scans: about 0.9–1.4 s |

Still to validate in UDF:

- [x] Run `tools/evaluate.py` with `bge-small` in UDF: 90/90 labels and actions, Tesseract 4.1 OCR included. A fixed score cutoff overlapped (spillage min 0.59 vs clean max 0.63), but the top content category separated all 20 unmarked docs, so spillage now uses a relative rule (`spillage_margin`, top category vs `general`)
- [x] Re-run with the relative rule (UDF, bge-small, 90 docs): 90/90 labels, 90/90 actions, 20/20 expected flags; spillage 10/10 caught, 0/20 false alarms, 0 flags on CUI/CONFIDENTIAL. Margins: spillage min +0.056, clean max -0.015, so `spillage_margin` set to +0.02
- [x] End to end through BIG-IP SSLO in UDF (L3 outbound, transparent): UNCLASSIFIED upload forwarded with `X-Data-Class: UNCLASSIFIED`; SECRET//NOFORN upload blocked with 403 before reaching the repo
- [x] Trusted TLS end to end in UDF: repo cert issued by an internal CA (trusted server-side), SSLO signing with a lab CA trusted on Windows; `curl` returns 200 without `-k`. Self-signed repo certs fail in SSLO either way (CA:TRUE stalls forging; CA:FALSE is rejected)
- [ ] Confirm which ICAP headers your SSLO version sends (client IP, user) and how it handles preview and 204
- [ ] Test each upload path: browser form, `curl -F`, PowerShell, and `PUT`
- [ ] Check service-down behavior: stop the ICAP server and confirm SSLO fails open or closed as configured
- [ ] Test large files near `max_body_mb` and a multi-page scanned PDF

Lessons from the first UDF build (network bypass, SSLO certificate trust, ICAP 204 handling) are in [LESSONS-LEARNED.md](LESSONS-LEARNED.md).

## Production scale-up

The production version keeps the same three layers and the same ICAP contract. It adds redundancy, a separate OCR worker pool, managed example sets and SIEM integration. The lab code can stay as is to start; the changes are in deployment and operations.

| Area | Lab | Production |
| --- | --- | --- |
| Classifier | One Python process | 3+ replicas as an SSLO ICAP pool (or on Kubernetes behind BIG-IP), health-checked through OPTIONS |
| OCR | Inline Tesseract | Separate OCR worker pool. Large scans go async (TAP or copy, then quarantine or retro-tag) so uploads don't stall |
| Semantic model | bge-small on CPU | Same, or a larger model on GPU (a T4 is plenty); versioned, from a signed internal model registry |
| Example sets | Files in `examples/` | Git-controlled per category, owned by the security office, CI evaluation before release. CTI and sensitive examples built and stored on the network they serve |
| Policy | `config.yaml` | Per-enclave policy (for example, block CONFIDENTIAL+ on unclassified networks); change control through the ISTag version |
| Logging | JSONL + syslog | Syslog/HEC to the SIEM, with file hash, user, label, flags and decision; retention per records policy |
| Tagging | `X-Data-Class` header | Same header for ABAC at the gateway and repository; write labels into file metadata (Purview/MIP, or ODNI ISM XML where required) |
| File types | txt, docx, pdf, images | Add xlsx, pptx, zip/7z (with depth limits), email (.eml/.msg), with password-protected files failing closed |
| Coverage | HTTPS uploads | Also RESPMOD for downloads, plus email (MTA milter) and SMB/NFS shares through a file-share scanner, since SSLO ICAP covers HTTP |

Sizing rule of thumb: text documents cost milliseconds of CPU, while OCR costs about a second per page per core. Size the pool on peak uploads per second times average OCR pages, with N+1 headroom.

ATO and governance points:

- **Decision support, not authority.** The classifier enforces policy on existing markings and raises leads. Derivative classifiers and security managers make classification decisions.
- **One classification domain.** Run it on the network it protects. Its tags can inform a cross-domain guard but never replace one.
- **Data minimization.** Log metadata and hashes, not document content. Restrict who can see flagged-file details.
- **Measured error rates.** Report per-label precision and recall from the evaluation harness at each release, and re-test when example sets or models change.
- **Known limits.** Markings in handwriting or very low-quality scans may OCR poorly. Deliberately obfuscated text (images with noise, renamed extensions, nested archives) needs extra controls. The semantic layer can't tell CONFIDENTIAL from SECRET by content alone, so it is advisory only.

Sources: [ISOO Marking Booklet](https://www.archives.gov/files/isoo/training/marking-booklet-revision.pdf) · [DISC dataset paper](https://scitepress.org/publishedPapers/2024/127634/pdf/index.html) · [MIT report on DISC](https://dspace.mit.edu/handle/1721.1/162628) · [CUI Marking Handbook dataset](https://huggingface.co/datasets/leeroy-jankins/CUI-Marking-Handbook)
