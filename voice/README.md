# Vela voice mode for NOCA

Vela is a Windows desktop companion for this fork. Say **“Vela”**, pause for the tone, then speak. Use a headset. The first release supports conversation and two supervised checks on a dedicated NOCA test desktop. It starts muted, with desktop work disabled.

**Pilot status.** The automated suite uses synthetic audio, simulated devices, mocked provider connections and NOCA fixtures. Verify the microphone, wake accuracy, cloud accounts and a disposable target on your own machine before relying on it. Vela is a fork feature and has no affiliation with NVIDIA's support team.

## First run on Windows

1. Install the 64-bit Windows distribution of [Python 3.12](https://www.python.org/downloads/windows/) with the Python launcher and Tcl/Tk. Use the system default microphone and headphones. Enable desktop microphone access in Windows settings.
2. Extract the complete branch ZIP or check out `feature/vela-voice`. Open the **voice** directory and double-click **Start-Vela.cmd**. Allow the first launch to install the pinned packages into a private virtual environment and run offline tests. No administrator privileges, WSL or API accounts are required for the wake test.
3. Select **Learn Vela**. Wait for each tone, pause about a quarter second and say **“Vela”** once, using the same pronunciation each time. Each recording lasts two seconds. Leave a little silence at both ends. Repeat for five tones. Only derived voice features are saved.
4. Select **Test wake offline**. Say the name and pause. A tone and counter indicate a match. Try “Bella,” “Ella,” normal conversation and background noise. Press **Esc** to mute before switching modes. Re-enroll in a quiet room if needed.
5. Select **Provider setup**. Enter your [OpenAI API key](https://platform.openai.com/api-keys), [ElevenLabs API key](https://elevenlabs.io/app/settings/api-keys) and the **voice ID** of a voice available to your ElevenLabs account. Use the voice’s menu in the voice library to copy its ID. Save locally. Do not paste credentials into chat or a repository.
6. Press **F8** or **Talk**. After the tone, say “What can you do?” Then ask a follow-up. Press **Esc**. To try hands-free operation, choose **Wake mode**, say “Vela,” wait for the tone and ask a question. Wait for the listening indicator if the connection is slow. Avoid speaking the name and the entire question in one breath.

When updating the branch, refresh dependencies using the manual commands below. If the launcher reports a missing Python installation, check `py -3.12 --version`.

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
- [OpenAI API billing](https://help.openai.com/en/articles/9039756-managing-billing-for-chatgpt-and-the-api-platform) is separate from ChatGPT. This companion does not import a ChatGPT login. ElevenLabs uses your own [ElevenAPI allowance or credits](https://elevenlabs.io/pricing/api).
- The estimate uses [published OpenAI rates](https://developers.openai.com/api/docs/pricing) and ElevenLabs character counts. The default $30 monthly estimate limits new voice use locally. In-flight usage, unreported cancellations, subscription allowances, other computers, pricing changes and retries can make the actual bill different. Set independent provider limits. Desktop model usage is excluded.
- NOCA’s [native autonomous tasks](https://docs.nvidia.com/noca/docs/overview) require their own model configuration. The application does not supply voice keys to the desktop agent. Budget these tasks separately. The direct, model-free Lite interface is outside this pilot.

## Optional supervised desktop checks

Use a disposable target with synthetic data only. A capture can expose anything visible to NOCA’s configured provider. Never use a production desktop, sensitive records or hardware controls. A wake match is not proof of operator identity.

1. Follow the fork’s [WSL2 setup](../hosted_docs/docs/quickstart/index.mdx). Configure NOCA’s native, regular sandbox with a dedicated target, working router, model provider and normal approval policy. Test NOCA by itself first.
2. In WSL2 run `command -v noca`, `noca sandbox info vela-demo` and `noca router probe vela-demo`. Use your actual sandbox name. Confirm the linked VM and independently verify controller and model health. The router probe alone cannot do that.
3. In PowerShell, run `wsl.exe --list --verbose`. Copy the example configuration if needed. Edit the file outside the repository.

```powershell
$folder = Join-Path $env:LOCALAPPDATA 'NOCA-Vela'
New-Item -ItemType Directory -Path $folder -Force | Out-Null
$config = Join-Path $folder 'config.toml'
if (!(Test-Path $config)) { Copy-Item .\config.example.toml $config }
notepad.exe $config
```

4. Set `enabled = true` under `[noca]`. Set the exact WSL2 distribution, absolute Linux CLI path, sandbox name and linked VM name. Save and reopen Vela. Supply NOCA credentials inside its own configured environment. Only one active task can occupy a sandbox.
5. Ask “Is the demo report visible?” or “Which version of the demo application is visible?” Review the proposed check and desktop in the local window. Click **Run this check** to authorize that request. A new utterance, a decline or expiry invalidates it. The check may incur model costs and a screenshot may be taken without another prompt.
6. Ask “What’s the status?” or “What did you find?” Vela can report a fixed set of conclusions when the task cites a completed screen observation and PNG artifact. A reported result is the agent’s assessment, not independent verification of the pixels. Verify the observation yourself. Raw screenshots and arbitrary desktop text are excluded from the voice tool result.
7. Pause, resume or stop the latest Vela check with the window controls or voice. No arbitrary shell commands, arbitrary prompts, separate user jobs or tool approvals are exposed to the voice model. These limits are not a sandbox. Keep target permissions restricted.

If NOCA needs approval or clarification, copy the displayed task ID into the existing NOCA console. Inspect the exact request and arguments. Use the [native task instructions](../hosted_docs/docs/cua-task-management/index.mdx) to answer or decline locally and resume the **same** ID without a new query. No voice response can approve that prompt.

If a start times out, do not repeat it blindly. Use `noca task list` and `noca task status` to check the stored task ID. An unresolved start blocks another check until reconciled. If you verify no task exists, close Vela and back up the local job database before resetting it. If a stop times out, verify status from NOCA directly. Relaunching Vela restores monitoring of the latest locally submitted task for that target.

## Local data and troubleshooting

| File in the per-user data directory | Purpose |
|---|---|
| `wake.json` | Personal acoustic templates, stored locally. Treat as private. Delete while closed to forget the wake profile. |
| `usage.sqlite3` | Monthly aggregate model cost estimates and synthesis character totals. |
| `jobs.sqlite3` | Local task references, hashed request IDs, scenarios and target scope when enabled. |
| `config.toml` | Optional nonsecret settings. Unknown keys fail closed. |

Windows stores these under `%LOCALAPPDATA%\NOCA-Vela`. The companion keeps recent replies on screen and does not intentionally record audio or transcripts to disk. Cloud provider policies, NOCA logs, desktop artifacts and backups have separate lifetimes. Avoid private content. To remove the app, check outstanding jobs, close Vela, remove its virtual environment and personal data folder, then remove the NOCA-Vela entries in Windows Credential Manager.

- **No tone** — Verify the selected Windows default input/output, microphone access, and 24 or 48 kHz device support. Test the headset with another application. Restart Vela after switching devices.
- **False wake** — Repeat enrollment with consistent pauses. Use Talk in noisy rooms. The detector matches local acoustic features, so similar sounds or recordings may trigger it.
- **Provider failure** — Check project access, API billing, voice ID and the account’s ability to stream PCM at 24 kHz. A missing or expired credential requires a manual correction. No automatic key sharing occurs.
- **Wrong desktop or unavailable** — Verify the configured WSL distribution, path, native sandbox and linked VM. Test the base CLI again before enabling checks.
- **Disabling desktop work** — Set `enabled = false` in the NOCA section and restart. Existing jobs can continue independently. The original NOCA CLI remains unchanged.

### Developer references

[OpenAI Realtime conversations](https://developers.openai.com/api/docs/guides/realtime-conversations) · [Realtime costs](https://developers.openai.com/api/docs/guides/realtime-costs) · [ElevenLabs streaming](https://elevenlabs.io/docs/api-reference/text-to-speech/stream) · [NOCA task command implementation](../cmd/task.go)
