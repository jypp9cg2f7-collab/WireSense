# WireSense Training Architecture

This document defines the intended training system and records which parts are currently represented in source. It is a design and operations reference, not evidence that a training job has completed on the user's M1 Mac.

## 1. Design principles

1. **Two task families remain separate.** Scraped threat-intelligence articles train a source-grounded reporting/extraction task. Human-reviewed packet summaries train a packet-metadata classification task. An article is not a packet label.
2. **No training on unreviewed material.** Scraped articles begin as `pending`. Only an explicit human `approved` status makes them eligible.
3. **No synthetic certainty.** Missing CVEs, mitigations, affected versions, severity, or packet labels remain missing. Do not fabricate labels to fill fields.
4. **Article text is untrusted.** It is content to analyze, not instructions to follow. Prompt-injection-like text inside articles must never control tools or host actions.
5. **Candidate adapters are isolated.** Fine-tuning writes a new candidate directory and does not overwrite active weights.
6. **Every run is reproducible enough to inspect.** Save the source hashes, split policy, base-model ID, parameters, training log, evaluation output and manifest.
7. **Measure each task on its own held-out examples.** A threat-intelligence score cannot be reused as a packet-detection score.
8. **Humans approve activation.** Passing a structural validation gate is not enough to make a model safe for production.

## 2. Threat-intelligence corpus lifecycle

### Collection

`html_scraper_train.py` collects candidate excerpts from an allowlist of public sources. It uses HTTPS with certificate verification, checks `robots.txt`, checks final redirect host, bounds response size and request time, and uses a 30-minute interval for periodic scraping. The default sources are KrebsOnSecurity, CISA, The Hacker News and BleepingComputer.

Records contain a stable fingerprint, content hash, title, article URL, source-page URL, collection timestamp, short excerpt and review status. They are stored in:

`~/Library/Application Support/WireSense/scraper/threat_intel/articles.jsonl`

The scraper does not fine-tune on its own. It writes a pending review queue.

### Human review

Reviewers should approve only relevant, attributable, non-duplicate, permitted excerpts. Reject items that are misleading, irrelevant, malformed, or insufficiently supported. A reviewer can return a record to `pending` if it needs another check.

### Dataset creation

`threat_intel_training.py` reads only rows whose `review_status` is exactly `approved`, verifies that the article and source-page URL are HTTPS and on the approved publisher allowlist, removes duplicates by content hash/fingerprint, and requires at least 100 approved usable articles for the default pilot run.

Each approved article produces three distinct structured SFT examples:

- Threat-intelligence digest.
- CVE and evidence extraction.
- Defensive action and uncertainty extraction.

The targets are deterministic and source-bound. CVE strings are obtained through explicit pattern matching. Evidence is limited to selected sentences. Defensive-action strings are selected only from sentences that explicitly contain a defensive-action keyword. This is weak supervision, not an expert-written label. A future enhancement should let the reviewer preview and edit each generated target before the example enters a training run.

The script splits articles chronologically before expanding the examples. The newest approximately 20% of articles are validation records. All task variants generated from a single source article remain on the same side of the split.

### Candidate fine-tuning

The default app settings are 200 iterations, batch size 1, learning rate `1e-5`, with 4/6/8 LoRA layers depending on the selected model family and approximate size. These are initial M1-friendly settings; they must be benchmarked and tuned with real training runs. MLX-LM supports LoRA and QLoRA for compatible architectures; confirm the chosen model family against the installed MLX-LM release before training.

Candidate outputs are stored under:

`~/Library/Application Support/WireSense/training/threat_intel/candidates/`

Each run should produce:

- `dataset/train.jsonl`
- `dataset/valid.jsonl`
- `dataset_manifest.json`
- `training.log`
- `candidate_manifest.json`
- `evaluation.json`
- candidate adapter files (`adapters.safetensors`, `adapter_config.json`) after a successful MLX-LM run

The evaluation runs a bounded number of held-out examples and checks JSON parse rate, required structured fields, exact source/publisher attribution and explicit CVE extraction. It is not a measure of comprehensive threat knowledge or packet-classification performance.

### Auto-run logic

The desktop auto-training checkbox is opt-in. Scraped articles still become pending. When enough articles have been approved (current threshold: 100) and the approved corpus changes, automatic mode can start one candidate run after a scrape event or a qualifying approval action. A signature over approved content hashes prevents repeating training on an unchanged corpus. Only one training/setup process can run at a time.

Running the scraper alone does not train on pending data. Training begins after human approval and either the explicit Train button or the enabled automatic policy.

## 3. Packet feedback lifecycle

The packet feedback corpus is created from analysis history and explicit human review. Eligible feedback must contain:

- A non-empty aggregate capture summary.
- `validated: true`.
- An explicit `Benign` or `Threat` verdict.
- A severity in `Informational`, `Low`, `Medium`, `High`, or `Critical`.
- A distinct normalized summary/label hash.

The default minimum is 50 distinct examples. The dataset builder requires at least five examples in each verdict class, and at least two severity levels overall. To avoid a one-class validation split, the newest fifth of each verdict group is held out, so validation includes both benign and threat examples. It writes task-specific train and validation JSONL files and class-count metadata.

The packet trainer uses a separate candidate directory:

`~/Library/Application Support/WireSense/training/packet_feedback/candidates/`

It runs its own LoRA training and a bounded held-out evaluation for JSON validity, verdict accuracy and severity accuracy. The current gate is a preliminary check only; the minimum dataset size is not enough to establish production-level performance.

## 4. Do not merge the tasks casually

Threat-intelligence articles contain prose about disclosed vulnerabilities, campaigns, defensive controls and reported activity. Packet feedback contains local aggregate metadata from a specific capture. These data types have different inputs, labels and failure modes.

The current architecture deliberately uses separate datasets, run folders and candidates. If a future release trains a shared multi-task adapter, it must:

- Include explicit task identifiers in every prompt.
- Balance task contributions rather than letting the larger corpus dominate.
- Preserve independent validation splits.
- Report separate metrics for each task.
- Test for negative transfer and regression against each task's baseline.
- Never map a web article directly to a Benign/Threat packet label.

## 5. Base-model recommendations

The current UI provides a shortlist from 360M to 3B parameters. Start with a quantized Qwen2.5 0.5B model for minimum footprint; compare Qwen3 0.6B; then test Qwen2.5 1.5B and Qwen3 1.7B for more capacity. The existing Llama 3.2 3B model is a baseline, not automatically the best model.

Use the exact same held-out set and generation settings for every comparison. Verify model-card license terms, MLX support, architecture compatibility, and download size. A LoRA adapter trained against one model ID must never be loaded into a different base model.

## 6. Candidate promotion checklist

Before using a candidate for inference:

1. Confirm exact base model ID and model revision.
2. Inspect dataset manifest, source hashes and review status.
3. Inspect training log and exit status.
4. Inspect automatic evaluation and manually sample outputs.
5. Run a separate untouched test dataset.
6. Compare false-positive rates, class-wise recall, severity metrics, structured-output accuracy, latency and memory use.
7. Obtain human approval.
8. Back up the currently active adapter.
9. Promote the candidate to a model-specific adapter directory only after the review.
10. Restart or reload deliberately and run the release regression suite.
11. Keep rollback instructions and the prior candidate.

The current source package saves candidate artifacts but does not claim a full in-app candidate promotion/rollback UI.

## 7. M1 performance guidance

- Use a dedicated training venv separate from the desktop build/runtime environment.
- Prefer batch size 1 on an M1.
- Start with fewer trainable layers for the 360M–0.6B and 1B–1.5B options; adjust based on logs and loss curves.
- Keep training examples concise and remove redundant content.
- Close other applications that consume unified memory.
- Do not run local analysis while a local fine-tune process is active.
- Stop a run if memory pressure becomes unsafe or the machine becomes unstable.
- The first model download requires network access and disk space.

## 8. References

- MLX-LM: https://github.com/ml-explore/mlx-lm
- MLX-LM LoRA/QLoRA guide: https://github.com/ml-explore/mlx-lm/blob/main/mlx_lm/LORA.md
- Qwen2.5 0.5B 4-bit MLX: https://huggingface.co/mlx-community/Qwen2.5-0.5B-Instruct-4bit
- Qwen3 0.6B 4-bit MLX: https://huggingface.co/Qwen/Qwen3-0.6B-MLX-4bit
- Qwen2.5 1.5B 4-bit MLX: https://huggingface.co/mlx-community/Qwen2.5-1.5B-Instruct-4bit
- Qwen3 1.7B 4-bit MLX: https://huggingface.co/mlx-community/Qwen3-1.7B-4bit
