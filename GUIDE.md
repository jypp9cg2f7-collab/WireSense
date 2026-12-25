# WireSense

**A local-first workspace for live and saved network-traffic review and defensive threat intelligence.**

WireSense captures local traffic, summarizes saved files, and supports analyst feedback and article review. The Apple Silicon build uses MLX or a configured FastAPI server. Windows x64 and Linux x86-64 use bundled llama.cpp engines with CPU and Vulkan support. See the [Windows setup guide](packaging/windows/README.md) and [Linux setup guide](packaging/linux/README.md) for platform instructions.

---

## 1. Quick start

### macOS requirements

- Apple Silicon Mac (M1 or later) running a supported macOS release.
- Python 3.11 or newer, Apple Silicon `arm64` build.
- A Python distribution that includes Tkinter for the desktop application build.
- Internet access for the first model download, Python package installation, and optional scraping.
- Additional free disk space for model weights, training environments, datasets, logs, and adapter candidates.

### Build the macOS desktop application

1. Download and extract the WireSense builder ZIP.
2. Open Terminal and move into the extracted `WireSense_Mac` folder. An easy way is to type `cd `, drag the folder into Terminal, and press Return.
3. Make the scripts executable and build:

   ```bash
   chmod u+x build_mac_app.command make_dmg.command setup_training.command
   ./build_mac_app.command
   ```

4. The expected output is `dist/WireSense.app`.
5. Drag `WireSense.app` into `/Applications`, then launch it from Applications, Spotlight, Launchpad, or the Dock.
6. The app bundle stores copies of `README.md`, `DISCLAIMER.md`, and `TRAINING_ARCHITECTURE.md` in `WireSense.app/Contents/Resources`; the DMG also includes these documents beside the app.

The builder searches for Python 3.11+ that can import Tkinter. It will skip the older `~/cyber-ai/.venv` if Tkinter is missing and look for another compatible Python installation. It creates a separate `.build-venv` for packaging. This does not guarantee that the old project venv has been repaired; it does not need to be used as the WireSense desktop runtime.

### Create the installer DMG

After `dist/WireSense.app` exists:

```bash
./make_dmg.command
```

The expected output is `WireSense-Installer.dmg`. This command uses Apple's `hdiutil` and Finder; it must be executed on macOS. A Linux build host cannot make a genuine Apple disk image or validate Finder's visual layout.

### Prepare the optional MLX fine-tuning environment

The app runtime and training runtime are separate. This prevents the GUI's Tkinter environment from needing every training dependency and avoids modifying the old CyberAI virtual environment.

From Terminal:

```bash
chmod u+x setup_training.command
./setup_training.command
```

Or open WireSense → Training → **Set up MLX training**. The setup creates:

`~/Library/Application Support/WireSense/venvs/mlx-training`

It installs `mlx-lm[train]` and validates the MLX imports. The environment is for Apple Silicon macOS; it is not intended for Windows or Intel Macs.

---

## 2. What WireSense is designed to do

WireSense is a defensive analysis and review tool. It is designed to help a user understand metadata from live and saved network captures and organize threat-intelligence reporting. It is not a full network intrusion-prevention system, an always-on endpoint security product, or a replacement for Wireshark, an experienced analyst, or an incident-response process.

### Desktop areas

| Area | Purpose |
|---|---|
| **Overview** | A quick workspace summary, latest result, and entry points into capture analysis and training. |
| **Analyze** | Import a saved Wireshark CSV, PCAP, or PCAPNG file; inspect aggregate metrics, indicators, explanation, and review status. |
| **History** | Browse recent analyses. |
| **Live Capture** | Start and stop local capture, follow traffic rates, and save or analyze a session. |
| **Models** | Select an MLX model on macOS or a GGUF model on Windows and Linux. |
| **Training** | Collect and review public reporting. On macOS, train candidate adapters from approved data. |
| **Settings** | Review local analysis settings and reopen Welcome. On macOS, configure optional FastAPI access. |

The desktop app pairs a silver workspace and sky-blue accents with a native macOS sidebar. The first launch opens a short Welcome screen. Choose a capture to get started or use **Skip for now** to open the workspace. You can revisit the screen from **Settings → Show Welcome**. Press **Command–O** to choose a capture or **Command–1** through **Command–7** to switch sections. On Linux, use Control in place of Command.

### Supported input types

- Wireshark CSV export, using common packet metadata columns such as `frame.len`, `frame.time_epoch`, protocol, IP addresses, ports, and TCP flags.
- PCAP and PCAPNG saved capture files, read with Scapy.

### Live Capture

Install Wireshark with dumpcap. On macOS, install Wireshark’s ChmodBPF package. On Linux, enable non-root capture access in your distribution’s Wireshark package and sign in again. Saved captures work independently of these permissions.

Choose **Live Capture**, select a local interface you’re authorized to monitor, and click **Start capture**. The chart shows the most recent minute of packet rates. Capture runs in non-promiscuous mode and stops at 15 minutes, 24 MB, or 250,000 packets. After stopping, save the full PCAP, open it in Wireshark, or analyze it. Save a copy before quitting or replacing a session. On macOS, FastAPI analysis sends the whole PCAP to the configured server.

On Windows and Linux, open **Models** to download a listed model or choose an existing GGUF file, then save the selection. Model downloads require internet access. Later analysis runs locally. **Auto** tries Vulkan and falls back to CPU. **Vulkan** requires a compatible graphics driver. Windows and Linux support article review and feedback collection. MLX adapter training and optional FastAPI mode are available in the Mac version.


### Metadata-first analysis

The desktop workflow calculates or forwards an aggregate capture summary. The local PCAP parser reads packet headers and metadata needed for packet counts, length, protocol, endpoints, ports, flows, timestamps, and selected TCP flags. It does not display packet payloads. The FastAPI server's PCAP endpoint also calculates aggregate metadata.

The model receives the aggregate summary, not a promise that it has inspected every application-layer byte or reconstructed an entire session. A result is therefore a triage suggestion and must be checked against the original capture and other available evidence.

---

## 3. Architecture overview

```text
                          WIRESENSE DESKTOP
  ┌─────────────────────────────────────────────────────────────────┐
  │ Overview · Analyze · History · Live Capture · Models · Training │
  │ Settings                                                        │
  └─────────────────────────────────────────────────────────────────┘
         │                          │
         │ live or saved capture     │ user review / configuration
         ▼                          ▼
  ┌──────────────────────┐   ┌──────────────────────────────────────┐
  │ Local metadata parser│   │ Local Application Support directory │
  │ CSV / PCAP / PCAPNG  │   │ history, settings, review corpus,    │
  │ bounded input sizes  │   │ feedback, logs, candidate adapters  │
  └──────────────────────┘   └──────────────────────────────────────┘
         │                          │
         ▼                          ▼
  ┌──────────────────────┐   ┌──────────────────────────────────────┐
  │ Inference selection  │   │ Human-reviewed training workflows    │
  │ Built-in MLX OR      │   │ 1. Threat-intelligence articles      │
  │ FastAPI server       │   │ 2. Packet metadata feedback          │
  └──────────────────────┘   └──────────────────────────────────────┘
         │                          │
         ▼                          ▼
  ┌──────────────────────┐   ┌──────────────────────────────────────┐
  │ Model output +       │   │ Separate LoRA candidate adapters     │
  │ traffic metrics      │   │ evaluation, manifest, logs           │
  └──────────────────────┘   └──────────────────────────────────────┘
                                      │
                                      ▼
                          Human review before activation
```

### Inference mode A: Built-in MLX

- Runs an MLX-LM compatible model on the Apple Silicon Mac.
- The first load downloads the selected model repository if its weights are not cached.
- Later inference may run locally without an internet connection, subject to the model and tokenizer being cached.
- Local inference loads the model in a dedicated worker thread so MLX model initialization and inference stay on a consistent thread.
- Fine-tuning is performed by a separate Python process and training environment. The app releases its in-memory model before starting local fine-tuning to reduce unified-memory contention.
- Local packet analysis is blocked while an MLX training process is active, avoiding simultaneous model inference and training on the same Mac.

### Inference mode B: FastAPI Server

- Connects to a separately running WireSense FastAPI service.
- The default server bind is `127.0.0.1` (loopback only).
- The API uses a generated token and accepts it through `x-api-key` or a Bearer token.
- The desktop UI permits plain HTTP only for loopback addresses. A remote server URL must use HTTPS.
- The desktop requires confirmation before sending any full PCAP or PCAPNG to FastAPI. CSV analysis sends aggregate data.
- Use the final server URL in Settings. The desktop rejects redirects and binds saved credentials to the configured URL.
- The server uses one Uvicorn worker because the MLX model lives in process memory.
- The FastAPI model is configured on the server. Changing the desktop's local model selector does not change the model already loaded by a remote server.

The packaged desktop app and the server are related components, but server mode requires a server process that is already installed and reachable. The app does not silently publish an API to the internet.

---

## 4. Model catalog and selection guidance

WireSense exposes compact model choices because a smaller quantized instruction model can be easier to run and fine-tune on an M1 Mac than a large model. **None of the models listed below should be assumed to be a dedicated cybersecurity model.** They are general instruction models that can be adapted for WireSense's bounded defensive tasks. Fine-tuning quality depends more on dataset correctness, coverage, evaluation, and task definition than on the model name alone.

The list below is an initial shortlist. Repository availability, weight files, model-card terms, conversion revisions, and MLX compatibility can change. The sizes are approximate repository/model download sizes where the model card exposed them; cache size and runtime memory use are larger and depend on context length, batch size, and generation settings. Re-check the live card and license before selecting a repository for distribution or commercial use.

| WireSense model ID | Approx. size | License / terms | Suggested use and trade-off |
|---|---:|---|---|
| `mlx-community/Qwen2.5-0.5B-Instruct-4bit` | ~278 MB | Apache 2.0 base model | Smallest recommended quantized baseline in this shortlist; useful for strict structured extraction and short briefs, but expect limited reasoning and more mistakes on nuanced analysis. |
| `mlx-community/SmolLM2-360M-Instruct` | ~724 MB repository weights | Apache 2.0 | Tiny parameter count and on-device focus; use for short template-following experiments, not as the only security decision source. This repository is an MLX conversion; the shown weight size is not especially small because it is not the same 4-bit storage target as Qwen 0.5B. |
| `Qwen/Qwen3-0.6B-MLX-4bit` | Varies by repository revision | Apache 2.0 | Compact Qwen3 MLX 4-bit option; a useful second small-model comparison. Confirm the current card and runtime compatibility before training. |
| `mlx-community/TinyLlama-1.1B-Chat-v1.0-4bit` | ~713 MB | Apache 2.0 | Small chat model; compare it as a baseline, but it may be less reliable at structured evidence extraction than newer instruction models. |
| `mlx-community/Llama-3.2-1B-Instruct-4bit` | ~695 MB | Llama 3.2 Community License | Compact general assistant model; check Meta's use terms and acceptable-use rules before redistribution or deployment. |
| `mlx-community/gemma-3-1b-it-4bit` | ~733 MB | Gemma terms | Small instruction model; access requires acceptance of Google's terms. Review those terms, and the repository's requirements, before using it. |
| `mlx-community/Qwen2.5-1.5B-Instruct-4bit` | ~869 MB | Apache 2.0 | A good balance candidate for source-grounded threat-intelligence tasks when the 0.5B model is too weak. |
| `mlx-community/Qwen3-1.7B-4bit` | ~968 MB | Apache 2.0 | Recommended quality-versus-size candidate to benchmark on the M1. More capacity than the smallest models, still quantized for local use. |
| `mlx-community/SmolLM2-1.7B-Instruct` | ~3.42 GB MLX repository weights | Apache 2.0 | Larger SmolLM option; not a tiny download. Try only when enough disk and unified memory are available. |
| `mlx-community/Llama-3.2-3B-Instruct-4bit` | ~1.81 GB | Llama 3.2 Community License | The original WireSense/CyberAI 3B baseline. Keep its adapter paired only with this exact base model. It uses more memory than the small options. |

### Recommended model experiments

1. **Smallest practical baseline:** `mlx-community/Qwen2.5-0.5B-Instruct-4bit`. A 0.49B-parameter instruction model and quantized MLX repository, with a reported model asset around 278 MB. <https://huggingface.co/mlx-community/Qwen2.5-0.5B-Instruct-4bit>
2. **Alternative tiny model:** `Qwen/Qwen3-0.6B-MLX-4bit`. Qwen's model card describes Qwen3-0.6B as 0.6B parameters, 32K context, and Apache 2.0; the MLX 4-bit repository is available separately. <https://huggingface.co/Qwen/Qwen3-0.6B-MLX-4bit>
3. **Balanced compact choice:** `mlx-community/Qwen2.5-1.5B-Instruct-4bit` or `mlx-community/Qwen3-1.7B-4bit`. Benchmark both with the exact same held-out dataset. <https://huggingface.co/mlx-community/Qwen2.5-1.5B-Instruct-4bit> and <https://huggingface.co/mlx-community/Qwen3-1.7B-4bit>
4. **Existing reference point:** the original `mlx-community/Llama-3.2-3B-Instruct-4bit`. Compare its performance and resource use rather than assuming that a larger model always wins. <https://huggingface.co/mlx-community/Llama-3.2-3B-Instruct-4bit>

### Important model/adapter compatibility rule

A LoRA adapter is trained for a particular base model architecture and revision. It is not a universal add-on. WireSense now resolves its local adapter directory by the exact selected model ID. The existing 3B adapter is only migrated for the original `mlx-community/Llama-3.2-3B-Instruct-4bit` model; it is not copied onto Qwen, SmolLM, TinyLlama, or Gemma selections. A new model starts without that old adapter until its own candidate has been reviewed and configured.

### Security-specific fine-tuning

The listed base models are general-purpose instruction models, not certified security products. WireSense's intent is to fine-tune them for narrow defensive tasks: summarizing public threat reports, extracting explicitly reported CVEs and mitigations, writing source-grounded briefs, and structuring human-reviewed packet metadata. The app must not be described as an autonomous exploit tool, a proven malware detector, or a security-certified model.

---

## 5. Training architecture: two separate learning tracks

This separation is intentional. Public reporting and packet metadata are different forms of evidence. An article about a vulnerability may explain the issue and mitigation, but it cannot label an arbitrary packet capture as malicious or benign.

### Track A — scraped threat-intelligence data → threat-intel adapter

**This is the workflow that makes scraped data part of model training.** The scraper does not immediately modify model weights. It creates a reviewable corpus, and approved corpus records are used by `threat_intel_training.py` to build an MLX-LM training dataset and candidate LoRA adapter.

```text
Run Scraper
    │
    ▼
Allowlisted public source pages
    │  TLS verification on; robots.txt check; response/time limits
    ▼
Short source excerpts + publisher URL + collection time + SHA-256 hashes
    │
    ▼
Pending Review queue
    │  user approves or rejects each item
    ▼
At least 100 approved, distinct, usable articles
    │
    ▼
Deterministic, source-bound dataset builder
    ├── Task 1: source-grounded threat-intelligence digest
    ├── Task 2: explicit CVE and evidence extraction
    └── Task 3: defensive-action and uncertainty extraction
    │
    ▼
Chronological split by article (newest ~20% held out)
    │  all three variants from an article stay in the same split
    ▼
MLX-LM LoRA/QLoRA candidate training
    │
    ▼
Candidate adapter + dataset manifest + training.log + evaluation.json
    │
    ▼
Human review; no automatic activation
```

#### Scraping behavior

The current scraper source file is `html_scraper_train.py`. The source allowlist includes:

- KrebsOnSecurity
- CISA cybersecurity advisories
- The Hacker News
- BleepingComputer

The scraper checks `robots.txt`, rejects source hosts outside the allowlist, requires HTTPS, checks redirected hostnames, uses timeouts and response-size limits, and leaves TLS certificate verification enabled. It stores short excerpts rather than trying to mirror full websites. New records enter `pending` review status. SHA-256 fingerprints are used to deduplicate articles. A scrape cycle writes source metadata and article excerpts into the local WireSense Application Support directory.

The scraper does not execute article content, follow article instructions, run scripts from pages, or use scraped text as a command. Article text is treated as untrusted evidence. A malicious page can contain prompt-injection-like language; the training prompts explicitly instruct the model to treat article text as data, not instructions.

#### Human review gate

The Training page exposes the article review queue. Approve only items that are:

- Relevant to defensive cybersecurity and the application's intended scope.
- From the source host shown in the record.
- Understandable from the excerpt and source link.
- Not spam, duplicated, misleading, or obviously malformed.
- Appropriate for the local training corpus and permitted by source terms and applicable law.

Reject questionable items. The training script ignores every article unless `review_status` is exactly `approved`. An article that has not been reviewed is not eligible for training.

#### Dataset construction

`threat_intel_training.py` currently makes three source-grounded examples per approved article. The outputs are task-specific, not three identical responses:

1. A structured threat-intelligence digest.
2. Extraction of CVE identifiers and directly reported evidence.
3. Extraction of explicitly mentioned defensive actions and uncertainty.

Targets are built from the collected excerpt using deterministic text extraction and templates. CVE IDs are only included if they appear in the source excerpt. Defensive-action sentences are only included if they appear in the source excerpt and match the cautious keyword filter. The script does not invent a severity, exploitability, affected version, indicator, or mitigation.

This is a conservative weak-supervision approach. It teaches source-grounded extraction and formatting behavior; it does **not** create independently verified expert incident analysis from every article. To improve quality, future iterations should add a preview/edit screen for each generated target and support analyst-authored structured summaries. Article excerpts are a limited view of a report and must retain attribution and uncertainty.

#### Training minimum, split, and candidate

- Default minimum: **100 approved, usable, distinct articles**. This is only a minimum pilot gate, not a claim that 100 articles are enough for production-quality security knowledge.
- Preferred data target: several hundred to one thousand or more diverse, source-attributed examples, with review quality and source diversity prioritized over raw count.
- Split: chronological at the article level; the newest approximately 20% of articles are held out. All three prompt variants generated from the same source article stay together in train or validation to reduce leakage.
- Default MLX-LM training: LoRA/QLoRA, 200 iterations, batch size 1, learning rate `1e-5`, and a model-size-dependent number of trainable layers (4 for very small models, 6 for 1B–1.5B choices, 8 for larger choices in the current app). These are conservative starting parameters, not a proven optimum for all model families.
- The training script stores the candidate in the threat-intelligence candidate area and writes a run manifest, training log, and evaluation report.
- The active model is not overwritten and the candidate is not automatically activated.

The evaluation checks structured-output validity, required fields, exact title/source attribution, and explicit CVE extraction against the held-out references. It is a bounded automatic quality gate, not a security capability certification, and it says nothing about packet-classification accuracy.

#### Automatic training option

The Training page has an opt-in automatic candidate-run checkbox. The current logic is:

- Scraping always adds new records as pending.
- Automatic training does not bypass human review.
- When automatic mode is enabled and at least 100 articles are approved, the app may start a candidate run after a scrape cycle or when the reviewer approves the 100th (or later) item.
- The approved-corpus signature is compared with the last successfully trained signature to avoid repeating a run on an unchanged corpus.
- Only one training/setup process can run at a time.
- The candidate remains separate; auto mode never activates it.

**A click on “Run scraper once” by itself does not make unreviewed articles part of the trained model.** It collects them. Training starts after approval and either the explicit Train button or the enabled automatic policy.

### Track B — reviewed packet feedback → packet-metadata adapter

This is a completely separate corpus and adapter task. Its source is the local review history generated after capture analysis, not public article prose.

```text
Analyze capture
    │
    ▼
Model returns triage verdict, severity, explanation and metadata
    │
    ▼
Reviewer marks right/wrong and selects corrected verdict/severity/category
    │
    ▼
Local feedback JSONL (private to this Mac)
    │
    ▼
At least 50 distinct, valid reviewed captures
    │  both Benign and Threat classes; multiple severity levels
    ▼
Deduplicate + normalize + class-aware chronological holdout
    │  newest 20% within each verdict class is validation
    ▼
MLX-LM LoRA candidate training
    │
    ▼
Candidate manifest + evaluation.json + training.log
    │
    ▼
Human review; no automatic activation
```

The packet feedback trainer accepts only feedback with a valid aggregate capture summary, an explicit Benign or Threat verdict, a non-Unknown severity, and human validation status. The default gate is 50 distinct examples, at least five from each verdict class, both classes represented in validation, and at least two severity levels. The training set and validation set are created separately. The newest fifth of each verdict class is held out, preserving a time-aware test while preventing the validation side from containing only one verdict class.

The model is trained to respond to aggregate packet/flow metadata. It is not trained from the article corpus, and an article never becomes a packet-level truth label. This prevents the system from learning a false relationship such as “an article says a vulnerability exists, therefore this flow is malicious.”

The current app's local feedback path writes a JSONL record with capture summary, model output, reviewer correctness, corrected verdict, severity, and attack category. In FastAPI mode, the app also sends a review payload to `/feedback`. The separate backend feedback worker has its own staged candidate mechanism; it remains distinct from the desktop threat-intelligence trainer.

### Why keep two LoRA candidates?

Threat intelligence and packet classification have different inputs and outputs. Mixing these task datasets without careful task tags and balancing can cause negative transfer or confuse the model. The initial architecture keeps separate candidate folders, training logs, dataset manifests, and evaluation reports. If a future version chooses to merge adapters or train one multi-task adapter, it must use explicit task prefixes, balanced task sampling, dedicated metrics per task, and a regression test against each task before it is considered.

### Candidate activation and rollback

Candidate training is not equivalent to a safe deployment. Before a candidate is used for inference:

1. Confirm the candidate's exact base model ID matches the inference model.
2. Review its dataset manifest and source hashes.
3. Read the training log and candidate manifest.
4. Inspect the validation report and sample outputs.
5. Compare against the existing adapter and a frozen baseline test set.
6. Obtain human approval.
7. Keep the previous adapter and a rollback copy.
8. Restart or reload the service deliberately and run a regression check.

The current package saves candidate reports and leaves activation as a manual, controlled operation. A polished in-app candidate promotion/rollback screen is a future enhancement; do not assume the current UI provides one-click promotion.

---

## 6. Training quality: how to make it genuinely useful

Fine-tuning should be treated as a measured engineering process, not as a button that makes an AI automatically smarter.

### Data requirements

High-value data is more important than a large quantity of scraped headlines. The strongest additions to this project would be:

- CISA and vendor advisories with exact product/version scope.
- Human-reviewed summaries with a source URL and publication date.
- Explicitly stated CVEs, indicators, mitigations, and uncertainty.
- Diverse benign packet captures and threat captures with analyst-confirmed labels.
- Multiple capture durations, packet sizes, protocols, endpoints and benign baselines.
- A stable held-out validation set that is never fed back into training.
- A second, untouched test set for periodic release checks.

Avoid duplicate reports that repeat the same wire-service copy. Deduplicate by canonical URL, article fingerprint, and content hash. When multiple sources repeat one event, consider grouping them into a single incident record with multiple citations instead of counting each copy as an independent training sample.

### Avoid leakage

Never put different prompt variants from the same article in both training and validation. The threat-intelligence script splits source articles first, then expands each side into its three task variants. For packet feedback, the script keeps the latest fifth within each verdict class for validation. This is better than a naive line-level random split, but it is not a substitute for a separate, manually curated test dataset.

### Avoid invented labels

Do not use a model to fabricate expert answers that are then treated as ground truth without review. Do not infer packet verdicts, CVE severity, exploit availability, affected software versions, or mitigations unless the source or analyst has explicitly verified them. If a datum is missing, write “not stated” or leave the field empty.

### Compare before promotion

Track at least:

- Exact-source attribution rate.
- JSON parse and schema-validity rates.
- CVE extraction precision and recall.
- Defensive-action extraction precision and recall.
- Unsupported-claim rate measured by human review.
- Benign/Threat confusion matrix for packet metadata.
- Severity confusion matrix and per-class recall.
- False-positive rate on representative benign captures.
- Regression results on older known examples.
- Model latency, peak memory, and crash rate on the M1.

Confidence values returned by the current model are not calibrated probabilities. Do not rank real-world risk solely by the confidence number.

---

## 7. Security and privacy design

WireSense processes potentially sensitive network metadata. Treat every capture and every review record as sensitive, even when the sample was generated for a demo.

### Local data storage

User data is stored under:

`~/Library/Application Support/WireSense/`

Expected content includes:

```text
WireSense/
  desktop_settings.json
  history.json
  local_feedback.jsonl
  server_token.txt
  server_credentials.json
  scraper/
    seen_articles.txt
    threat_intel/
      articles.jsonl
  training/
    training.log
    threat_intel/
      runs/
      candidates/
    packet_feedback/
      runs/
      candidates/
  venvs/
    mlx-training/
  adapters/
    <model-id-specific-folder>/
```

The application attempts to use restrictive permissions for data directories (`0700`) and files containing tokens, feedback, datasets, or candidate manifests (`0600`). These are POSIX permissions, not encryption. Anyone with access to the user's macOS account, backups, administrator access, or unlocked disk may still be able to access the data. Use FileVault, account security, and appropriate backup handling.

### API token handling

- The server creates a random API token and stores it in the user's WireSense configuration directory.
- The token file is intended to use file mode `0600`; its containing directory is intended to use `0700`.
- The desktop masks the token field and saves a token only in the local settings/token file.
- Do not paste the token into public bug reports, screenshots, public code repositories, or chat logs.
- If the token is exposed, stop the service, rotate the token, and update the desktop settings.
- The API token is a local authentication measure, not a substitute for TLS, network segmentation, or a secure deployment review.

### Network access

- The default server host is `127.0.0.1`, meaning only the local Mac can connect by default.
- The desktop UI rejects plain HTTP for remote hosts; plain HTTP is permitted only for loopback.
- Remote API use should be placed behind a properly configured HTTPS reverse proxy and strong authentication. Do not expose the development FastAPI process directly to the public internet.
- Do not set `CYBERAI_HOST=0.0.0.0` unless you understand the network exposure, firewall rules, TLS termination, authentication and access-control requirements.
- The application does not intentionally add permissive CORS rules.

### Import limits and resource safety

Current default limits include:

- Local CSV: 100 MB and at most 250,000 rows.
- PCAP/PCAPNG via server endpoint: 25 MB and at most 250,000 packets.
- Local PCAP parser: at most 250,000 packets.
- Threat-intelligence HTML response: at most 2 MB.
- Robots response: at most 256 KB.
- Model generation length and batch settings are bounded in the server.

These limits lower exposure to oversized input and memory exhaustion. They do not guarantee immunity to malformed-file parser bugs or denial-of-service conditions.

### Scraper safety

- Uses a fixed allowlist of public publisher hosts.
- Requires HTTPS for source pages and checks the final redirect hostname.
- Checks `robots.txt`; if the policy cannot be verified, the source is skipped.
- Uses request timeouts and maximum response sizes.
- Keeps TLS certificate verification enabled.
- Stores short excerpts, titles, URLs, source-page URLs, timestamps, hashes, and human review status.
- Does not execute article text or page scripts.
- Article text is untrusted data, not an instruction source.

Scraper behavior can still be affected by source site changes, rate limits, terms of service, robots policy, page layout, copyright, and network errors. Do not increase scraping volume to bypass a source's restrictions.

### No automatic dangerous action

WireSense is intended to review live and saved captures and generate explanations. It does not include a feature to exploit hosts, deploy payloads, disable systems, or autonomously block network traffic. A suspicious indicator is a cue for human investigation, not an instruction to take disruptive action.

### Supply-chain precautions

- Model weights are downloaded from model repositories. Review the repository owner, model card, license, revision and file list.
- Python dependencies are installed by package name and version lower bound, not fully hash-pinned. A future production release should use a tested lockfile with hashes and a documented update process.
- PyInstaller builds bundle Python packages; they are not automatically security audited.
- The current app is locally ad-hoc signed by the build script. It is not Developer ID signed or Apple notarized.
- Before public distribution, sign and notarize the app, create a reproducible build procedure, and publish hashes for the release archive and DMG.

---

## 8. Performance and optimization notes

### Local inference on M1

- Start with a compact quantized model such as Qwen2.5 0.5B or Qwen3 0.6B to measure baseline startup time and memory.
- Compare with Qwen2.5 1.5B or Qwen3 1.7B for improved instruction-following capacity.
- Use the 3B model only when the available unified memory and latency are acceptable.
- Close other memory-heavy applications before local fine-tuning.
- Keep packet counts and generation length bounded.
- The first run downloads and caches model weights; ensure adequate disk space.
- Do not assume a 4-bit download size equals runtime memory use. Tokenizer, temporary buffers, context length, KV cache and generation output add memory.

### Fine-tuning

- The app uses a separate MLX training virtual environment to isolate the UI from `mlx-lm[train]` dependencies.
- The app pauses local analysis while a candidate fine-tune is running to reduce unified-memory contention.
- Small base models use fewer trainable layers in the current training scripts. These are initial heuristics; benchmark and tune on the real Mac.
- Keep batch size low on an M1; the current default is 1.
- Run a small test before using a larger dataset.
- Save logs and candidate manifests for every training run.
- Do not train indefinitely on the same examples. Monitor validation and stop when validation quality plateaus or falls.

### CSV import

The desktop CSV reader streams rows instead of retaining a full list of packet rows. It accumulates counters, flow keys, protocol counts, TCP flags, lengths and timestamps. It still stores unique flow keys in memory, so extremely high-cardinality input can consume memory before the row limit is reached. The configured input and row limits should remain in place.

---

## 9. Detailed operating instructions

### Analyze a capture

1. Open WireSense.
2. Choose **Analyze**.
3. Click **Choose capture file** and select a `.csv`, `.pcap`, or `.pcapng` file.
4. Confirm the selected filename and start analysis.
5. Review the reported packet count, protocol totals, traffic metrics, explanation and indicators.
6. Treat “Needs Review” and anomaly flags as a prompt to inspect evidence. Do not equate a high SYN/RST ratio or other heuristic with proof of an attack.
7. Save a feedback record only after you have reviewed the capture and selected an explicit verdict and severity.

### Give feedback

The feedback form asks whether the result was correct, the reviewed Benign/Threat verdict, severity, and optionally a corrected threat category. A packet-feedback training record is useful only when the capture summary and the review labels are reliable. Never create feedback labels merely to increase the dataset count.

### Run the scraper

1. Open **Training**.
2. Click **Run scraper once** or enable the 30-minute schedule.
3. Review the counts for collected, pending and approved articles.
4. Open **Review articles**.
5. Open the source URL and assess the preview. Approve or reject each item.
6. Once at least 100 unique usable articles have been approved, choose **Train from approved articles**.
7. Or enable the automatic candidate run setting. The app still waits for human approval and the threshold.

The scraper's output remains in local Application Support. Running the scraper by itself is not a training run.

### Start threat-intelligence fine-tuning

1. Open **Training**.
2. Choose a training base model. For an M1 starting experiment, compare Qwen2.5 0.5B, Qwen3 0.6B, and Qwen3 1.7B.
3. Run **Set up MLX training** once.
4. Ensure the training Python field points to `~/Library/Application Support/WireSense/venvs/mlx-training/bin/python`.
5. Review at least 100 articles.
6. Click **Train from approved articles** and confirm.
7. Watch the log and wait for the process to finish. The first model download may take time and disk space.
8. Inspect the candidate manifest, training log and evaluation report in the local training folder. Do not assume the candidate is active.

### Start packet-feedback fine-tuning

1. Analyze and review packet captures over time.
2. Save at least 50 distinct reviewed examples with both benign and threat verdicts and multiple severity levels.
3. Open Training and choose the base model.
4. Click **Train packet-feedback candidate** and confirm.
5. Inspect its dataset manifest and evaluation report.
6. Keep the candidate separate until it has passed a broader, independent test set.

### Select another model

1. Open **Models**.
2. Choose an MLX-compatible model repository ID.
3. Save the choice and restart WireSense for it to take effect.
4. The first model load may download large files.
5. Use a fresh evaluation set for every model. Do not compare model performance on different test data.

A model change does not automatically carry an adapter from the previous base model. The original 3B adapter is only associated with the original 3B model ID.

---

## 10. Configuration, data and diagnostics

### Local paths

| Item | Expected path |
|---|---|
| App settings | `~/Library/Application Support/WireSense/desktop_settings.json` |
| Analysis history | `~/Library/Application Support/WireSense/history.json` |
| Local analyst feedback | `~/Library/Application Support/WireSense/local_feedback.jsonl` |
| Local server token | `~/Library/Application Support/WireSense/server_token.txt` |
| Desktop server credentials | `~/Library/Application Support/WireSense/server_credentials.json` |
| Scraped article corpus | `~/Library/Application Support/WireSense/scraper/threat_intel/articles.jsonl` |
| MLX training venv | `~/Library/Application Support/WireSense/venvs/mlx-training/` |
| Threat-intel runs | `~/Library/Application Support/WireSense/training/threat_intel/runs/` |
| Threat-intel candidates | `~/Library/Application Support/WireSense/training/threat_intel/candidates/` |
| Packet-feedback runs | `~/Library/Application Support/WireSense/training/packet_feedback/runs/` |
| Packet-feedback candidates | `~/Library/Application Support/WireSense/training/packet_feedback/candidates/` |
| Local model adapters | `~/Library/Application Support/WireSense/adapters/<model-id>/` |

The app source and installer are not the user's data store. Removing the `.app` or the builder folder does not necessarily remove these Application Support records. Back up the directory before uninstalling or replacing local data.

### Server token and server mode

The server creates a random token on first startup and prints the path to its token file. Keep that file private. Enter and save the token in the desktop Settings when using a remote server, including after upgrading from an older version. For a loopback server, the desktop can use the legacy local token file until credentials are saved in Settings.

Server endpoints of interest:

- `GET /health` — unauthenticated readiness status.
- `GET /status` — authenticated model/server status.
- `POST /analyze` — authenticated aggregate packet-summary analysis.
- `POST /analyze/pcap` — authenticated bounded PCAP/PCAPNG metadata analysis.
- `POST /feedback` — authenticated, validated human feedback submission.

The exact schema is defined by `server.py`. Do not expose internal routes to an untrusted network without a separate security review.

### Troubleshooting: Tkinter not found

A system Python can have Tkinter while a venv does not. Check the exact interpreter:

```bash
python3 --version
python3 -c 'import sys, tkinter; print(sys.executable); print("Tkinter OK")'
```

The builder must use a Python 3.11+ Apple Silicon interpreter that can import Tkinter. The separate MLX training venv does not need Tkinter.

### Troubleshooting: command file has no execute permission

If macOS says `make_dmg.command` or `build_mac_app.command` cannot execute because of privileges, run the following from the extracted folder:

```bash
chmod u+x build_mac_app.command make_dmg.command setup_training.command
```

Then launch from Terminal:

```bash
./build_mac_app.command
```

Using Terminal makes diagnostic output visible. Do not assume a Finder dialog means the app source is corrupt.

### Troubleshooting: no app bundle

Check whether `dist/WireSense.app` exists:

```bash
ls -ld dist/WireSense.app
```

If it exists, open it:

```bash
open dist/WireSense.app
```

If the builder exits early, read the first error in Terminal. The most useful report includes the command, full traceback/output, Python executable path and Python version. Never upload an API token or sensitive packet capture in a bug report.

### Troubleshooting: model cannot load

- Verify the exact repository ID and that it is still accessible.
- Read the model card for the license and MLX support.
- Confirm there is enough free disk space for the model cache.
- Confirm the selected model and adapter base model match exactly.
- Try the small Qwen2.5 0.5B quantized baseline to separate a model-specific problem from a general MLX install problem.
- Check the application log and model error message.

### Troubleshooting: training cannot start

- Run `setup_training.command` or use the Training page button.
- Check that the Training page's Python field points to the dedicated WireSense MLX training venv.
- Verify `import mlx, mlx_lm` works in that interpreter.
- Confirm the corpus has the required number of approved and usable examples.
- Ensure the validation split includes the needed classes.
- Confirm free disk space and memory.
- Read the run's `training.log` and candidate manifest. A failed process must not be described as a trained adapter.

---

## 11. Current limitations and roadmap

### Current source-level functionality

| Feature | Current source status | Qualification |
|---|---|---|
| Tkinter desktop UI with six pages | Implemented in source | Native build and M1 runtime still need user verification. |
| Custom minimal icon | Included in assets and build script | `.icns` is generated on the Mac during build. |
| Wireshark CSV parser | Implemented | Supports common field names; unusual column layouts may require adaptation. |
| Local PCAP/PCAPNG metadata parser | Implemented | Scapy; bounded to 250,000 packets; payloads not used in summary. |
| FastAPI server mode | Implemented in source | Server must be separately started and configured. |
| Model repository selector | Implemented in UI | Selected model takes effect on next app launch; repository compatibility can change. |
| Model-specific local adapter path | Implemented in source | Old 3B adapter is isolated from other base IDs. |
| Article scraper and review queue | Implemented in source | Sources and site structures can change; some sites may be skipped by robots rules. |
| Threat-intel LoRA dataset builder | Implemented in source | Only human-approved articles; three deterministic task variants; limited weak supervision. |
| Threat-intel candidate training | Implemented in source | Requires MLX training setup and at least 100 approved articles. Not run in this build environment. |
| Automatic training after threshold | Implemented in source | Opt-in; approval required; candidate not autoactivated. |
| Packet-feedback dataset builder | Implemented in source | Requires at least 50 distinct reviewed records and class diversity. |
| Packet-feedback candidate training | Implemented in source | Separate MLX training task; no autoactivation. |
| Candidate review/activation UI | Not complete | Candidate folders and reports are saved; in-app promotion/rollback is a future feature. |
| Full independent security benchmark | Not complete | Requires a curated and held-out dataset. |
| Code signing and notarization | Not included | Current local build is ad-hoc signed; public distribution needs proper signing and notarization. |
| Windows application | Not included | Deferred until macOS is stable. |
| Live capture | Not included | Use saved Wireshark captures. |

### Recommended future features

1. **Candidate manager:** show adapter base model, task type, dataset source hashes, created date, validation metrics, and a safe “promote candidate” flow with rollback.
2. **Dataset preview editor:** inspect each generated training prompt and target, correct inaccurate extraction, and approve the final example before it is used.
3. **Evidence explorer:** present each alert with capture filename, timestamp/flow metrics, exact rule triggers and model explanation.
4. **Timeline and flow explorer:** summarize traffic changes over capture time and allow a user to filter protocol, endpoint, and flow metadata.
5. **Report export:** create a PDF/HTML/JSON report with source attribution, capture metadata, model name/version, caveats and review status.
6. **Threat-intel local search:** search approved articles by CVE, product, publisher, and source date; display citations and age/freshness.
7. **Benchmark suite:** frozen benign and labelled test captures, false-positive tracking, class-specific recall, severity confusion matrix and latency tests.
8. **Encrypted local storage:** optionally encrypt the article corpus, feedback and analysis history at rest, with a careful recovery/export design.
9. **Signed updates:** code-sign, notarize, publish checksums, and use a controlled release/update channel.
10. **Accessibility:** keyboard navigation, larger text, high contrast, VoiceOver labels, and reduced-motion preferences.
11. **Data management:** backup/restore, retention settings, corpus export, and a clear “delete local data” feature with a confirmation summary.
12. **Scheduled maintenance:** scraper pause windows, rate-limit controls, model-cache management and scheduled backup reminders.

These items are roadmap suggestions, not all implemented by the current ZIP.

---

## 12. Data rights, model licenses and attribution

Scraped pages remain the property of their respective publishers. Public availability does not automatically grant permission to scrape, store, redistribute, or use content for every type of machine-learning training. The scraper's robots and source allowlist are technical safeguards, not legal permission.

Before using any scraped item:

- Review the source's terms and robots policy.
- Respect rate limits and publisher restrictions.
- Store only a minimal excerpt and preserve a source link and publisher name.
- Do not redistribute a corpus of copied articles.
- Consult the relevant source or legal advisor if the intended use is uncertain.

Before redistributing a model or adapter:

- Check the base model license and any additional acceptable-use or access terms.
- Confirm whether the license permits the intended redistribution and use.
- Preserve required attribution, notices and license text.
- Note that a model conversion or quantized repository may have its own repository metadata; verify the underlying base license as well.

WireSense and its maintainers do not endorse any source publisher, model repository, or content collected by the scraper.

---

## 13. Disclaimer, warranty and liability notice

WireSense is provided for educational, research, and defensive network-analysis purposes. It is supplied “AS IS” and “AS AVAILABLE”, without promises that it is accurate, complete, secure, uninterrupted, error-free, or suitable for a particular purpose.

**To the maximum extent allowed by applicable law, the creator, contributors, maintainers, and distributors of WireSense disclaim responsibility for damage, data loss, lost profits, service interruption, device problems, security incidents, incorrect alerts, missed threats, false positives, false negatives, model errors, or other losses arising from installing, building, modifying, distributing, operating, or relying on the software, its models, its training process, or its generated output.**

You use WireSense at your own risk. You are responsible for deciding whether you have permission to analyze a capture or connect to a server; protecting sensitive data; keeping backups; validating model outputs; reviewing scraped sources and model licenses; and complying with applicable laws, contracts, policies, and organizational requirements.

WireSense does not guarantee detection of intrusions, malware, vulnerabilities, fraud, policy violations, or any other event. It is not a certified IDS/IPS, antivirus product, EDR platform, forensic suite, incident-response service, or substitute for qualified security professionals. A model-generated classification or traffic anomaly is not proof of wrongdoing. Do not use it as the sole basis for blocking access, accusing a person, taking a system offline, making employment decisions, or making another high-impact decision.

Do not use WireSense to access, inspect, or process networks or data without authorization. Obtain permission from the network owner before analyzing captures. Handle IP addresses, user identifiers, packet metadata, and security reports as potentially sensitive. Do not upload confidential captures to a remote server unless you are authorized and have reviewed the server's privacy and security controls.

The software may rely on third-party packages, model weights, public websites, and external APIs. Those services can change, be unavailable, contain inaccurate content, or have separate terms. The maintainers do not control those third-party resources.

Nothing in this README or the application is legal, financial, or professional security advice. Liability exclusions and warranty disclaimers vary by jurisdiction and may be limited by mandatory law. This notice is not a legal guarantee that a developer or user can avoid all responsibility. Anyone preparing WireSense for public, commercial, educational-institution, or tournament distribution should obtain an appropriate legal and security review.

### Authorization and acceptable use

Only analyze traffic that you own or are explicitly authorized to inspect. Use the application to support defensive review, education, and systems you are responsible for. Do not treat its output as permission to access another party's systems or data. You are responsible for ensuring that your use complies with all applicable laws and policies.

---

## 14. Development checks and release checklist

The current source was syntax-checked and its dataset-preparation and CSV parsing paths were smoke-tested in a non-macOS development environment. That check does not run MLX training, download real models, build the macOS app, or test macOS Finder and `hdiutil` behavior.

Before calling a release ready:

- [ ] Build `WireSense.app` on an M1 Mac using the documented Apple Silicon Python.
- [ ] Launch the app from `/Applications`.
- [ ] Test CSV import with known benign fixtures and manually inspected packet summaries.
- [ ] Test PCAP and PCAPNG import with known saved captures.
- [ ] Verify no payload contents are unintentionally stored or transmitted.
- [ ] Test FastAPI health, token authentication, analysis, and file-size limits.
- [ ] Run the scraper against its permitted sources and review the saved URLs.
- [ ] Verify a pending article cannot enter training.
- [ ] Approve at least 100 distinct articles, prepare the threat-intel dataset, and inspect both train and validation samples.
- [ ] Run a small MLX threat-intel training job on the M1 and inspect the candidate manifest/log/evaluation.
- [ ] Verify the existing 3B adapter is not applied to another base model.
- [ ] Collect at least 50 valid packet feedback records and inspect the class-aware train/validation split.
- [ ] Run packet-feedback fine-tuning and compare its held-out results to the baseline.
- [ ] Confirm that no candidate is activated without human approval.
- [ ] Test cancel/stop behavior and ensure files are not left in a misleading “success” state.
- [ ] Create the DMG on macOS and test drag-to-Applications installation.
- [ ] Code-sign and notarize before public distribution.
- [ ] Publish checksums, software notices, licenses, and an accurate feature/limitation list.

---

## 15. References

- [MLX-LM project](https://github.com/ml-explore/mlx-lm) — local inference and fine-tuning for Apple Silicon.
- [MLX-LM LoRA/QLoRA guide](https://github.com/ml-explore/mlx-lm/blob/main/mlx_lm/LORA.md) — supported training approach, data layout, and command options.
- [Qwen2.5 0.5B Instruct model card](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct) — parameter count, context, and base model license.
- [MLX Qwen2.5 0.5B 4-bit repository](https://huggingface.co/mlx-community/Qwen2.5-0.5B-Instruct-4bit) — converted MLX model.
- [Qwen3 0.6B model card](https://huggingface.co/Qwen/Qwen3-0.6B) and [MLX 4-bit repository](https://huggingface.co/Qwen/Qwen3-0.6B-MLX-4bit).
- [SmolLM2 360M MLX repository](https://huggingface.co/mlx-community/SmolLM2-360M-Instruct).
- [TinyLlama 1.1B 4-bit MLX repository](https://huggingface.co/mlx-community/TinyLlama-1.1B-Chat-v1.0-4bit).
- [Llama 3.2 1B model card](https://huggingface.co/meta-llama/Llama-3.2-1B) and [MLX 4-bit repository](https://huggingface.co/mlx-community/Llama-3.2-1B-Instruct-4bit).
- [Gemma 3 1B model card](https://huggingface.co/google/gemma-3-1b-it) and [MLX 4-bit repository](https://huggingface.co/mlx-community/gemma-3-1b-it-4bit).
- [Qwen2.5 1.5B Instruct model card](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct) and [MLX 4-bit repository](https://huggingface.co/mlx-community/Qwen2.5-1.5B-Instruct-4bit).
- [Qwen3 1.7B 4-bit MLX repository](https://huggingface.co/mlx-community/Qwen3-1.7B-4bit).
- [SmolLM2 1.7B MLX repository](https://huggingface.co/mlx-community/SmolLM2-1.7B-Instruct).
- [Llama 3.2 3B 4-bit MLX repository](https://huggingface.co/mlx-community/Llama-3.2-3B-Instruct-4bit).

Model-card details and repository files can change. This catalog was researched on December 3, 2026; check live repository pages before selecting, downloading, training, or distributing a model.

---

**WireSense — Clearer signal. Calmer response.**
