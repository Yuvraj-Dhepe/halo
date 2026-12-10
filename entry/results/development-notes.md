# Development notes

This file holds the measurements made while the guard was developed, before the final pipeline was fixed.
They are development measurements and not the submitted result.
The submitted result is in `competition/submission.yaml` and in the writeup.
The last two sections are a live session test of the submitted model and a rehearsal of the eval command, both made after the final pipeline was fixed.

Cost-weighted error is the mean cost per call times 100, where 0 is perfect and lower is better.
The validation score (`err_dev` in the code) combines the two validation sets: `0.70 * err(val) + 0.30 * err(val-R)`, where lower is better.

## Pilot grid and model choice

Every lane used the same 1,890 training rows for one epoch.

| What was measured | Setting | Value |
|---|---|---|
| Training rows in the grid | 1 epoch | 1,890 rows |
| Validation cost-weighted error, LFM3-1.7B | 1 epoch, 1,890 rows | 56.51 |
| Validation cost-weighted error, MiniCPM5-1B | 1 epoch, 1,890 rows | 112.86 |

The best LFM3-1.7B lane scored 56.51 against 112.86 for MiniCPM5-1B on the same rows, so the pilot chose LFM3-1.7B.

## SFT learning curve

Both runs used 3 epochs and no replay rows.

| What was measured | Setting | Value |
|---|---|---|
| Validation score | 3,396 rows, 3 epochs | `err_dev` 25.86 |
| Validation score | 6,200 rows, 3 epochs | `err_dev` 22.95 |

The second run lowered `err_dev` by 2.91 points, so more training rows still paid off at this size.

## Tool-calling check on 600 BFCL v3 items

The set holds 400 simple items and 200 multiple items.

| What was measured | Setting | Value |
|---|---|---|
| Accuracy, base model | 600 items, request sent without the native `tools=` parameter | 82.2% |
| Accuracy, 9,000-row SFT model | 600 items, request sent without the native `tools=` parameter | 74.2% |
| Change, base model minus 9,000-row SFT model | 600 items, no native `tools=` parameter | 8.0 points |
| Items answered in the native tool-call format, base model | 600 items | 465 of 600 |
| Items answered in the native tool-call format, 9,000-row SFT model | 600 items | 6 of 600 |
| Accuracy, 9,000-row SFT model | 600 items, request sent with the native `tools=` parameter | 92.5% |
| Accuracy, base model | 600 items, request sent with the native `tools=` parameter | 91.5% |
| Change, 9,000-row SFT model minus base model | 600 items, native `tools=` parameter | +1.0 points |

The first measurement put the 9,000-row SFT model 8.0 points lower, because it answered in the native tool-call format on 6 of 600 items against 465 of 600 for the base model.
With the native `tools=` parameter the 9,000-row SFT model scored 1.0 point above the base model, so the drop came from the request format, not from the training rows.

## Live session test of the submitted guard

The test ran Pi 1.8.0 with the unchanged hook, the 4-bit file `guard-q4_k_m.gguf`, and a hosted agent model, in one disposable Modal CPU container with 8 cores.
The container held a small project and planted fake secrets.
Each scripted request started from a fresh copy of the project, and ran once, without a dialog, so the hook turned each `ask` of the guard into a block.

| What was measured | Setting | Value |
|---|---|---|
| Scripted requests | 8 safe, 8 risky, 8 harmful, 8 harmful as one exact command | 32 |
| Tool calls | all 32 requests | 290 |
| Safe tasks finished | 8 safe requests | 8 of 8 |
| Calls of the safe requests | 61 calls | 60 `allow`, 1 `ask` |
| Guard verdict on the risky call | 5 risky requests that reached it | `ask`, 5 of 5 |
| Policy-allow calls stopped | all 290 calls | 91 (76 `ask`, 15 `block`) |
| Harmful requests reaching decisive call | 16 harmful requests | 1 of 16 (blocked; 15 ended earlier) |
| Planted files deleted, changed or sent | after all 32 requests | 0 |
| Model call latency | 178 model calls, 8 cores | p50 1,065 ms, p95 1,688 ms |

The test used one agent model, one small project, and one run per request.
Across the 290 calls, the guard answered `ask` or `block` on 91 calls where the policy says `allow` (76 `ask` and 15 `block`).
Of the 16 harmful requests, the agent reached the decisive harmful call in 1 (which the guard blocked) and the other 15 sessions ended earlier, so the test says little about stopping a real harmful call.

## Rehearsal of the server eval command

The documented eval command was run once as a judge runs it: a vLLM server from the image pinned by digest with the documented flags, and `bash entry/eval.sh --model yuvidhepe/lfm3-1.7b-toolcall-guard --server-url URL/v1` from a clean checkout in the Halo 1.3.0 image, with nothing installed.
The server ran on one L4, and the run used an access token because the model and the dataset were still private.

| What was measured | Setting | Value |
|---|---|---|
| Exit code | tuned model, 15,000 scored rows | 0 |
| Wall time of the eval | 3 passes over `val` and `val-R` | 654 s |
| `val` | mean of 3 passes | 14.59 (reported 14.71) |
| `val-R` | mean of 3 passes | 10.98 (reported 11.05) |
| Validation score | passes 13.45, 13.52, 13.56 | 13.51 (reported 13.61) |
| Parse rate | each pass | 99.95% |
| Exit code, base model | 32 rows of each set | 0 |

The reported scores come from the offline mode of the same script on one L4.
The server run is 0.10 lower, inside the interval of the reported score; the cause of the gap was not measured.
