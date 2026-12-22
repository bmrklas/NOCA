# Vela voice mode for NOCA

Vela is a Windows desktop companion for this fork. Say **“Vela”**, pause for the tone, then speak. Use a headset. Use [NOCA Standard](#run-a-standard-task) for spoken or typed tasks across applications, or choose Lite for read-only checks. An experimental adapter can use [your ChatGPT plan](#use-your-chatgpt-plan) for autonomous reasoning. It starts muted, with desktop work disabled.

**Pilot status.** The automated suite uses synthetic audio, simulated devices, mocked provider connections and NOCA fixtures. Verify the microphone, wake accuracy, cloud accounts and a disposable target on your own machine before relying on it. Vela is a fork feature and has no affiliation with NVIDIA's support team.

## First run on Windows

1. Install the 64-bit Windows distribution of [Python 3.12](https://www.python.org/downloads/windows/) with the Python launcher and Tcl/Tk. For voice, use the system default microphone and headphones and enable desktop microphone access in Windows settings.
2. Extract the complete branch ZIP or check out `feature/vela-voice`. Open the **voice** directory and double-click **Start-Vela.cmd**. Allow the first launch to install the pinned packages into a private virtual environment and run offline tests. No administrator privileges, WSL or API accounts are required for the wake test.
3. Select **Learn Vela**. Wait for each tone, pause about a quarter second and say **“Vela”** once, using the same pronunciation each time. Each recording lasts two seconds. Leave a little silence at both ends. Repeat for five tones. Only derived voice features are saved.
4. Select **Test wake offline**. Say the name and pause. A tone and counter indicate a match. Try “Bella,” “Ella,” normal conversation and background noise. Press **Esc** to mute before switching modes. Re-enroll in a quiet room if needed.
5. Select **Provider setup**. Enter your [OpenAI API key](https://platform.openai.com/api-keys), [ElevenLabs API key](https://elevenlabs.io/app/settings/api-keys) and the **voice ID** of a voice available to your ElevenLabs account. Use the voice’s menu in the voice library to copy its ID. Save locally. Do not paste credentials into chat or a repository.
6. Press **F8** or **Talk**. After the tone, say “What can you do?” Then ask a follow-up. Press **Esc**. To try hands-free operation, choose **Wake mode**, say “Vela,” wait for the tone and ask a question. Wait for the listening indicator if the connection is slow. Avoid speaking the name and the entire question in one breath.

The launcher refreshes dependencies on the first launch of version 0.3.0. If the launcher reports a missing Python installation, check `py -3.12 --version`.

### Manual installation and checks

Run these commands in PowerShell from the extracted `voice` folder.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m vela --doctor
.\.venv\Scripts\python.exe -m vela
```

The doctor reports the local configuration and whether required credentials are present. It does not print their values, contact a provider, open a microphone or prove that a key works. The launcher uses the pinned export in `requirements.txt`. Developers can alternatively use `uv sync --frozen` followed by `uv run --frozen python -m unittest discover -s tests -v`.

## Use your ChatGPT plan

In Windows, run **Start-Vela.cmd** following steps 1 and 2 above. For typed tasks, text questions and Lite checks, skip microphone setup, enrollment and voice keys.

1. Select **ChatGPT plan** → **Continue with ChatGPT**. Choose an eligible account and workspace in your system browser. Review the request to use your ChatGPT plan and grant permission if you want to proceed. Return to Vela.
2. Pick an available model. Type a short question and click **Ask with plan**. Only the entered text and Vela's instructions go to OpenAI for that request. No microphone, desktop access, chat history, WSL or Platform API key is involved. Each question stands alone.
3. On a later launch, open **ChatGPT plan** and select **Refresh models**. To change profiles, select a saved registration and click **Switch account**. To add one, select **Add another account or workspace** and continue in the browser. **Sign out active** removes that session locally and attempts remote revocation. Follow any warning about disconnecting in ChatGPT settings.

[Sign in with ChatGPT](https://developers.openai.com/siwc/token-sharing-open-source) is available to eligible Plus and Pro users. OpenAI decides eligibility and model availability. Requests use your shared ChatGPT allowance or available credits. **Manage usage** opens [ChatGPT settings](https://chatgpt.com/settings/usage) to inspect usage and adjust limits. If a limit is reached, review it and select **Refresh models** when ready to try again. There is no automatic retry or switch to a paid Platform key.

Vela's [plan requests](https://developers.openai.com/siwc/token-sharing-open-source/models-and-inference) use the public Responses API with streaming enabled and response storage disabled (`stream: true`, `store: false`). Vela accepts an answer only after completion. [Current limits](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations) exclude Realtime voice, transcription and hosted computer use. Signing in leaves the selected NOCA backend and all voice settings unchanged.

## Run a Standard task

NOCA Standard is the primary engine. It uses the native planner, runs the approved steps in the desktop, browser or terminal, and assesses the result. A typed task uses no voice services. Vela starts muted with desktop work disabled. Choose **one** setup below.

| What you want | Setting in `[noca]` | Who provides reasoning |
|---|---|---|
| Standard with your existing NOCA setup | `backend = "native"`, `reasoning = "router"` | Your configured NOCA providers. Charges can apply. This preserves older native configurations that omit `reasoning`. |
| Standard with a ChatGPT plan | `backend = "native"`, `reasoning = "chatgpt"` | Experimental Vela adapter for both planning and execution on a dedicated operator. Eligible requests use ChatGPT plan allowance or credits. |
| Lite with a ChatGPT plan | `backend = "lite"` | Vela asks one question per approved screenshot. The previous `backend = "chatgpt"` spelling remains compatible. |

**Use an isolated test desktop with synthetic data.** The agent can change files and interact with applications. NOCA stores task text and artifacts. The task text can appear in local process arguments. Screenshots, app contents, tool results and instructions can go to the selected provider. Keep real patient information, credentials and hardware controls out of the pilot. This build has not been validated for clinical use or live acquisition.

### Standard with ChatGPT OAuth

This is a fork-specific integration for a locally installed open-source app. It requires an eligible ChatGPT account, plan consent and a model that accepts images and custom function calls. Actual account access and model compatibility must be tested on your PC. Sign-in does not convert a regular OpenAI API key or change the billing on other NOCA installations.

1. In Windows, follow steps 1 and 2 under **First run**. [Sign in and test a text question](#use-your-chatgpt-plan). An image-capable, tool-capable model is needed for the next steps.
2. Use a dedicated WSL2 operator with a clean NOCA configuration, the stock Linux `noca` CLI, systemd, Docker, `lsof`, and Python 3 at `/usr/bin/python3`. Follow the [operator prerequisites](../hosted_docs/docs/quickstart/index.mdx#windows-wsl2-setup). Stop before configuring model routes, registering a target or creating sandboxes. Run the following from the extracted `voice` directory **in WSL** as the distribution's default non-root user.

```bash
command -v noca
bash setup-standard-plan.sh
bash setup-standard-plan.sh --install
noca --output json router status
```

The first script invocation previews the changes. Installation creates a local authentication key in `~/.config/noca-vela/`, installs the two routes and starts the router. It refuses an existing installation. Preserve your existing environment if it refuses. You can use the existing provider option below, or set up a separate clean operator. After a reboot, start the dedicated router using `bash setup-standard-plan.sh --start` before probing the sandbox. A fresh shell may show the provider key as missing because only the running router receives the key.

3. Start the NOCA gateway and [register a dedicated Windows target](../hosted_docs/docs/docs/vm-byovm.mdx). The WSL operator and the target are separate. Keep the target's interactive Windows session logged in and unlocked with the controllers running. Confirm NOCA can access that session. Create one normal native sandbox, with parsing off. Substitute your registered target name. If the creation prompt already linked your target, skip the separate link command.

```bash
noca sandbox create --name vela-demo
noca sandbox link vela-demo demo-desktop
noca sandbox info vela-demo
noca router probe vela-demo
```

4. Close Vela. In PowerShell, run `wsl.exe --list --verbose` to identify the distribution. Open your per-user settings from the extracted `voice` directory.

```powershell
$folder = Join-Path $env:LOCALAPPDATA 'NOCA-Vela'
New-Item -ItemType Directory -Path $folder -Force | Out-Null
$config = Join-Path $folder 'config.toml'
if (!(Test-Path $config)) { Copy-Item .\config.example.toml $config }
notepad.exe $config
```

Set the existing block to match the distribution, the absolute Linux CLI path from `command -v noca`, the sandbox and the exact linked VM.

```toml
[noca]
enabled = true
backend = "native"
reasoning = "chatgpt"
sandbox = "vela-demo"
target = "demo-desktop"
distro = "Ubuntu"
executable = "/usr/local/bin/noca"
```

5. Restart Vela. Open **ChatGPT plan**, sign in or refresh models, choose your model and close the panel. Check the displayed account and model in the task review before submission.

### Standard with an existing provider

Use an existing regular native sandbox with a working [inference router](../hosted_docs/docs/docs/inference.mdx), dedicated test target and standard approval policy. Verify it with `noca sandbox info vela-demo`, `noca router probe vela-demo` and a harmless native task first. Use step 4 above with `reasoning = "router"` and your own values. Skip the setup script. Restart Vela. This option leaves billing with the configured NOCA providers even when you sign into ChatGPT for text questions. A successful probe only verifies the built-in router response.

### Try a task across applications

1. With audio muted, type a goal into the field beside **Review task**. Start with “Open the synthetic demo folder in File Explorer. Put the names of its first three files in a new unsaved Notepad document. Leave it open.” Create a demo folder first and specify its location. After validation, try “In BrainAvatar, open the sample EDF for playback and put the displayed file name in an unsaved Notepad window. Do not start acquisition.” The latter is a proposed test, with no guarantee of compatibility.
2. For speech, configure voice providers, say “Vela,” wait for the tone, then state the task. Each task accepts a single line of up to 1,500 printable characters. Check the wording Vela understood. Choose **Start task** or **Decline**. Voice reviews expire in up to 12 seconds, typed reviews in 90 seconds. A new utterance can cancel a voice review.
3. Keep Vela open. **Status**, **Pause**, **Resume**, **Result** and **Stop** refer to the last Vela submission on that target. Muting does not stop a task. A stop request is cooperative and cannot undo completed changes. Vela speaks a short status and keeps raw task output out of speech. Inspect evidence in the NOCA console.

```bash
id='paste-the-task-id-shown-in-Vela'
noca task status vela-demo --task-id "$id"
noca task feedback list vela-demo --task-id "$id"
noca task result vela-demo --task-id "$id"
```

4. When prompted, inspect the exact proposed action and arguments. Follow [NOCA's approval and recovery instructions](../hosted_docs/docs/cua-task-management/index.mdx) and resume the same ID when appropriate. The voice model cannot grant approval. Vela never supplies blanket approval flags. If a start times out, check `noca task list` and status before doing anything else. A duplicate or uncertain start is blocked.

### What the ChatGPT adapter does

Both stock [native aliases](../hosted_docs/docs/docs/inference.mdx) point to the same local provider, `vela-plan`. The default native Chat Completions protocol stays in place. Vela converts the local function schemas, text and screen evidence into [Responses API](https://developers.openai.com/siwc/token-sharing-open-source/models-and-inference) requests using the selected model. NOCA owns action selection, schema validation, approvals and execution. No OpenAI hosted computer-use tool is requested. Custom token caps, stop sequences, a separate parser, Codex mode and a shared router are outside this adapter's scope.

The dedicated router listens on WSL loopback port 8090. For a confirmed task only, Vela starts a local provider on WSL loopback port 18189 authenticated by the local key. Framed requests travel over private process pipes. The ChatGPT OAuth credentials stay with the Windows app. A final completed model response is required before NOCA receives a proposed action. A plan failure closes the adapter without switching to a paid API key. Do not share the operator with other users or apps, or modify the router while Vela is active. The router is host-wide and does not identify individual callers.

As a pilot safeguard, Vela closes the provider at the first of 60 upstream model requests, 20 minutes, a failed exchange, a terminal task state or app shutdown. These are local limits, independent of plan usage and the voice estimate. The clock includes time waiting for approvals. Closing the provider does not cancel work already underway. If the session ends early, inspect and stop any unfinished task in NOCA. Automatic model reconnection to an old task is disabled. Verify the target state before starting a new task.

## Optional Lite checks

This option uses NOCA Lite to take one screenshot for a question about a visible demo report or application version. The model cannot click, type, launch apps or execute commands. **Use a disposable desktop with synthetic data only.** A screenshot can include everything visible. NOCA retains the capture and request history in its sandbox. Vela sends the image to OpenAI only after you approve the check, and keeps local check identifiers without a second screenshot copy.

1. Follow the [WSL2 setup](../hosted_docs/docs/quickstart/index.mdx). For this [Lite session](../hosted_docs/docs/docs/managed.mdx#lite), use a registered test target that is free to link. In WSL, substitute your actual names. Run creation and linking once. Use a fresh session ID when starting a new session.

```bash
command -v noca
noca sandbox create --name vela-lite --lite
noca sandbox link vela-lite demo-desktop
noca sandbox info vela-lite
noca task session start vela-lite --session-id vela-check-1
noca task session status vela-lite
```

2. Close Vela. Copy [config.example.toml](config.example.toml) to `%LOCALAPPDATA%\NOCA-Vela\config.toml` if needed. Edit the existing `[noca]` block. Use the distribution from `wsl.exe --list --verbose` and the CLI path from `command -v noca`.

```toml
[noca]
enabled = true
backend = "lite"
sandbox = "vela-lite"
target = "demo-desktop"
distro = "Ubuntu"
executable = "/usr/local/bin/noca"
```

3. Restart Vela. In **ChatGPT plan**, sign in or refresh models, choose a model that accepts images and click **Close**. Look for **Using ChatGPT plan for NOCA Lite**. Keep the microphone muted and click **Check report** or **Check version**. Review the target, account and model. Select **Run this check** once. Declining or letting the prompt expire cancels capture. Verify the result yourself.
4. **Result** shows the latest check in this run. **Stop** cancels pending local work. An image already sent can still count against usage. Vela leaves the Lite session open. When finished, verify the active session is yours and close it in WSL with `noca task session terminate vela-lite --status succeeded` or the appropriate status. Session termination preserves its artifacts.

You can also ask for these checks by voice after configuring voice providers. The spoken request and reply incur separate voice usage. No ChatGPT OAuth token is passed to NOCA, Realtime or ElevenLabs. To turn off checks, set `enabled = false` and restart. For cross-application tasks, use the [Standard setup above](#run-a-standard-task). A managed target may be linked to one sandbox at a time.

## Controls

| Control | What happens |
|---|---|
| Talk or F8 | Starts a conversation without requiring wake enrollment. Tap once. The microphone remains online for follow-ups until idle or muted. |
| Wake mode | Waits locally, connects on a match, then returns to local detection after 15 idle seconds. Say the word separately from the request. |
| Test wake offline | Runs the same local detector and a counter. Opens no voice network connection. |
| Quiet or F9 | Interrupts the current reply. Leaves the conversation and any desktop job running. |
| Mute or Esc | Closes the microphone and ends the voice session. Does not stop an accepted NOCA task. |
| “Go to sleep” | Requests the end of this conversation. Wake mode goes back to local detection, Talk goes back to muted. |
| “Mute microphone” | Requests complete microphone shutdown. Use Esc for a deterministic immediate mute. |
| “Stop the task” | Requests a cooperative stop of Vela’s latest task. Check the actual status. Already completed actions remain in effect. |

Keys work when the window has focus. Voice controls depend on the model understanding the request. Speak over a response to interrupt. There is no acoustic echo canceller, so speakers can cause self-interruption. The window needs to stay open. Closing it terminates voice mode and local polling. Check the NOCA console for any active job.

## Provider choices and charges

In the default mode, OpenAI `gpt-realtime-2.1-mini` receives 24 kHz microphone audio **after** activation and the ready tone. The model returns text or a function call. Vela waits for a completed response before dispatching any tool or sending a short reply to ElevenLabs `eleven_v4_turbo`. ElevenLabs streams PCM audio into the local player. An interrupted reply is discarded. If speech synthesis fails, read the text in the window. No automatic second synthesis charge is requested.

To use only OpenAI audio, copy [config.example.toml](config.example.toml) to `%LOCALAPPDATA%\NOCA-Vela\config.toml`, set `mode = "openai"` in the voice section, and restart. The default native voice is `marin`. Only the OpenAI key is required in that mode. Windows Credential Manager stores app-entered secrets. Process environment variables `OPENAI_API_KEY`, `ELEVENLABS_API_KEY` and `ELEVENLABS_VOICE_ID` override saved values.

- Local enrollment and standby use no paid speech API. Installation downloads packages.
- [OpenAI API billing](https://help.openai.com/en/articles/9039756-managing-billing-for-chatgpt-and-the-api-platform) is separate from ChatGPT. Both voice modes require an OpenAI Platform key. ElevenLabs uses your own [ElevenAPI allowance or credits](https://elevenlabs.io/pricing/api).
- The estimate uses [published OpenAI rates](https://developers.openai.com/api/docs/pricing) and ElevenLabs character counts. The default $30 monthly estimate limits new voice use locally. In-flight usage, unreported cancellations, subscription allowances, other computers, pricing changes and retries can make the actual bill different. Set independent provider limits. Desktop model usage is excluded.
- Standard reasoning uses the selected ChatGPT plan adapter or your own NOCA provider. Check each provider's usage separately. Lite captures need no NOCA reasoning model, but sending the image to ChatGPT uses plan allowance or credits.

## Local data and troubleshooting

| File in the per-user data directory | Purpose |
|---|---|
| `wake.json` | Personal acoustic templates, stored locally. Treat as private. Delete while closed to forget the wake profile. |
| `usage.sqlite3` | Monthly aggregate model cost estimates and synthesis character totals. |
| `jobs.sqlite3` | Local task references, hashed request IDs, scenarios and target scope when enabled. |
| `chatgpt.sqlite3` | Windows user-scoped DPAPI protects saved ChatGPT registrations and renewable session credentials. Keep this file private. |
| `plan-welcome-v1` | Records acknowledgement of the first-use notice. |
| `config.toml` | Optional nonsecret settings. Unknown keys fail closed. |

Windows stores these under `%LOCALAPPDATA%\NOCA-Vela`. The companion keeps recent replies on screen and does not intentionally record audio or transcripts to disk. Cloud provider policies, NOCA logs, desktop artifacts and backups have separate lifetimes. Avoid private content. To remove the app, check outstanding jobs, sign out of each connected ChatGPT account, close Vela, remove its virtual environment and personal data folder, then remove the NOCA-Vela entries in Windows Credential Manager.

- **No tone** — Verify the selected Windows default input/output, microphone access, and 24 or 48 kHz device support. Test the headset with another application. Restart Vela after switching devices.
- **False wake** — Repeat enrollment with consistent pauses. Use Talk in noisy rooms. The detector matches local acoustic features, so similar sounds or recordings may trigger it.
- **Provider failure** — Check project access, API billing, voice ID and the account’s ability to stream PCM at 24 kHz. A missing or expired credential requires a manual correction. No automatic key sharing occurs.
- **Wrong desktop or unavailable** — Verify the configured WSL distribution, path, selected backend, sandbox type and linked VM. For Lite, verify the session is running. Test the base CLI again before enabling checks.
- **Disabling desktop work** — Set `enabled = false` in the NOCA section and restart. Existing jobs can continue independently. The original NOCA CLI remains unchanged.

### Exercise the adapter offline

The launcher's offline unit tests use mock providers. For a separate integration check on Linux, run these commands from the repository's `agent` directory. The first command installs frozen test dependencies. The test exercises the real NOCA planner, executors and assessor through a temporary loopback provider. It simulates the router alias change, OAuth, upstream model replies and target controllers.

```bash
uv sync --frozen --no-dev
.venv/bin/python ../voice/integration/standard_agent.py
.venv/bin/python ../voice/integration/standard_agent.py --stream
```

### Developer references

[OpenAI Realtime conversations](https://developers.openai.com/api/docs/guides/realtime-conversations) · [Realtime costs](https://developers.openai.com/api/docs/guides/realtime-costs) · [ElevenLabs streaming](https://elevenlabs.io/docs/api-reference/text-to-speech/stream) · [NOCA task command implementation](../cmd/task.go)
