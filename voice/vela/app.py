# SPDX-License-Identifier: Apache-2.0
"""Desktop entry point. The window and the async controller share one event loop."""

import argparse
import asyncio
import sys
import tkinter as tk

from .audio import Audio
from .controller import Controller
from .jobs import Jobs
from .settings import CREDENTIALS, MODEL, Settings, credential, directory, save_credentials
from .usage import Meter

BG, CARD, INK, SUB, MINT = "#0e1724", "#19273a", "#f2f6fa", "#aec2d6", "#68e5c0"


def label(parent, text, size=10, color=INK, bold=False, **opts):
    return tk.Label(
        parent,
        text=text,
        font=("Segoe UI", size, "bold" if bold else "normal"),
        fg=color,
        bg=parent["bg"],
        anchor="w",
        justify="left",
        **opts,
    )


def button(parent, title, command, primary=False):
    bg, fg = (MINT, BG) if primary else ("#2c405a", INK)
    item = tk.Button(
        parent,
        text=title,
        command=command,
        bg=bg,
        fg=fg,
        font=("Segoe UI", 10, "bold"),
        activebackground="#a8f5df",
        activeforeground=BG,
        relief="flat",
        padx=9,
        pady=7,
        cursor="hand2",
    )
    item.pack(side="left", padx=(0, 6), fill="x", expand=True)
    return item


def row(parent, gap=10):
    container = tk.Frame(parent, bg=parent["bg"])
    container.pack(fill="x", pady=(gap, 0))
    return container


class Window:
    def __init__(self, win, config, folder, meter, jobs):
        self.win, self.config, self.meter = win, config, meter
        self.closing = False
        self.dialog = self.decision = None
        self.setup_dialog = None
        self.controller = Controller(config, folder, Audio(), meter, self, jobs)
        win.title("Vela  /  NOCA")
        win.configure(bg=BG)
        win.minsize(560, 470)
        win.protocol("WM_DELETE_WINDOW", self.finish)
        base = tk.Frame(win, bg=BG, padx=20, pady=16)
        base.pack(expand=True, fill="both")
        header = row(base, 0)
        label(header, "Vela", 23, bold=True).pack(side="left")
        label(header, "NOCA    /    VOICE", 10, MINT, True).pack(side="right")
        self.mic = label(base, "Muted · microphone off", 15, MINT, True)
        self.mic.pack(fill="x", pady=(8, 0))
        voice = "ElevenLabs" if config.mode == "elevenlabs" else "OpenAI voice"
        label(
            base,
            f"OpenAI Realtime Mini    /    {voice}    /    {config.idle_seconds}s idle",
            color=SUB,
        ).pack(fill="x")
        line = row(base, 14)
        for title, mode in (("Talk   F8", "talk"), ("Wake mode", "wake")):
            button(line, title, lambda m=mode: self.controller.begin(m), mode == "talk")
        button(line, "Quiet   F9", self.quiet)
        button(line, "Mute   Esc", self.controller.mute)
        line = row(base, 6)
        button(line, "Learn Vela", lambda: self.controller.begin("enroll"))
        button(line, "Test wake offline", lambda: self.controller.begin("test"))
        button(line, "Provider setup", self.setup)
        self.messages = tk.Text(
            base,
            height=6,
            width=57,
            wrap="word",
            bg=CARD,
            fg=INK,
            padx=12,
            pady=8,
            font=("Segoe UI", 10),
            relief="flat",
            state="disabled",
            spacing3=5,
        )
        self.messages.pack(fill="both", expand=True, pady=(14, 0))
        self.say(
            "Start with Learn Vela or press F8 for a conversation. Wait for the tone. "
            "Press Esc before changing modes. Use a headset to avoid echo."
        )
        self.joblabel = label(base, "Desktop controls off", 10, SUB, wraplength=520)
        self.joblabel.pack(fill="x", pady=(12, 0))
        if jobs:
            self.joblabel.configure(text=f"NOCA   /   {jobs.sandbox}   /   {jobs.target}")
            self.task = tk.StringVar()
            tk.Entry(
                base,
                textvariable=self.task,
                state="readonly",
                relief="flat",
                readonlybackground=BG,
                fg=SUB,
                width=50,
            ).pack(fill="x")
            controls = row(base, 4)
            for name in ("Status", "Result", "Pause", "Resume", "Stop"):
                button(controls, name, lambda op=name: self.controller.control("job_" + op.lower()))
        self.cost = label(base, "", 9, SUB)
        self.cost.pack(fill="x", pady=(10, 0))
        win.bind("<F8>", lambda _: self.controller.begin("talk"))
        win.bind("<F9>", lambda _: self.quiet())
        win.bind("<Escape>", lambda _: self.controller.mute())

    def quiet(self):
        asyncio.create_task(self.controller.silence())

    def state(self, message):
        self.mic.configure(text=message, fg="#ffce87" if "online" in message else MINT)

    def say(self, message):
        self.messages.configure(state="normal")
        self.messages.insert("end", message + "\n")
        if int(self.messages.index("end-1c").split(".")[0]) > 25:
            self.messages.delete("1.0", "2.0")
        self.messages.see("end")
        self.messages.configure(state="disabled")

    def job(self, reply):
        self.joblabel.configure(text=self.config.target + "   /   " + reply["message"])

    def identity(self, task_id):
        self.task.set(task_id)

    def dismiss(self, choice=False):
        if self.decision and not self.decision.done():
            self.decision.set_result(choice)
        if self.dialog:
            self.dialog.destroy()
        self.dialog = None

    async def confirm(self, scenario):
        self.dismiss()
        prompt = tk.Toplevel(self.win, bg=CARD, padx=20, pady=18)
        self.dialog = prompt
        self.decision = asyncio.get_running_loop().create_future()
        prompt.title("Review NOCA request")
        prompt.transient(self.win)
        prompt.protocol("WM_DELETE_WINDOW", self.dismiss)
        prompt.bind("<Escape>", lambda _: self.controller.mute())
        expiry = min(12, self.config.idle_seconds - 1)
        action = "Check for a demo report" if scenario == "report_visible" else "Check app version"
        label(prompt, action, 14, MINT, True).pack(fill="x")
        label(
            prompt,
            f"{self.config.sandbox}  /  {self.config.target}\n\n"
            "NOCA may send a screenshot of this desktop to its model provider. "
            f"Use a test desktop with synthetic data only. This request expires in {expiry} seconds.",
            wraplength=365,
        ).pack(fill="x")
        choices = row(prompt)
        button(choices, "Decline", self.dismiss)
        button(choices, "Run this check", lambda: self.dismiss(True), True)
        try:
            return await asyncio.wait_for(self.decision, timeout=expiry)
        except TimeoutError:
            return False
        finally:
            if self.dialog is prompt:
                self.dismiss()
            self.decision = None

    def setup(self):
        self.controller.mute()
        if self.setup_dialog:
            self.setup_dialog.lift()
            return
        if sys.platform != "win32":
            self.say("Set provider environment variables before launch. See voice/README.md.")
            return
        self.dismiss()
        prompt = tk.Toplevel(self.win, bg=CARD, padx=20, pady=18)
        self.setup_dialog = prompt

        def close_setup():
            self.setup_dialog = None
            prompt.destroy()

        prompt.title("Provider setup")
        prompt.transient(self.win)
        prompt.protocol("WM_DELETE_WINDOW", close_setup)
        prompt.bind("<Escape>", lambda _: close_setup())
        prompt.grab_set()
        label(prompt, "Windows Credential Manager", 14, MINT, True).pack(fill="x")
        label(
            prompt,
            "Leave fields blank to keep existing values. Environment variables take priority.",
            wraplength=395,
        ).pack(fill="x")
        fields = {}
        names = CREDENTIALS if self.config.mode == "elevenlabs" else CREDENTIALS[:1]
        for name in names:
            label(prompt, name, 9, SUB).pack(fill="x", pady=(10, 3))
            fields[name] = tk.Entry(prompt, width=46, show="*", font=("Segoe UI", 11))
            fields[name].pack(fill="x")

        def save():
            try:
                save_credentials({k: item.get() for k, item in fields.items()})
                missing = [k for k in names if not credential(k)]
                self.say(
                    "Still needed: " + ", ".join(missing)
                    if missing
                    else "Credentials available. Press Talk to connect."
                )
            except Exception:
                self.say("Cannot access Windows Credential Manager. Check your Windows account.")
            close_setup()

        controls = row(prompt)
        button(controls, "Cancel", close_setup)
        button(controls, "Save locally", save, True)

    def finish(self):
        self.closing = True
        self.controller.mute()

    async def run(self):
        if self.controller.jobs:
            self.controller.poller = asyncio.create_task(self.controller.poll())
        try:
            while not self.closing:
                if self.meter.total >= self.meter.limit * 0.75:
                    self.cost.configure(fg="#ffce87")
                self.cost.configure(
                    text=f"Voice estimate this month    ${self.meter.total:.2f}  /  "
                    f"${self.meter.limit:.2f}     ·     Desktop costs excluded"
                )
                self.win.update()
                await asyncio.sleep(0.012)
        finally:
            await self.controller.shutdown()
            self.win.destroy()


def main():
    parser = argparse.ArgumentParser(description="Vela voice companion")
    parser.add_argument(
        "--doctor",
        action="store_true",
        help="Check local settings without opening a mic or network connection",
    )
    args = parser.parse_args()
    folder = directory()
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    try:
        config = Settings.load(folder)
        jobs = (
            Jobs(
                config.sandbox,
                config.target,
                folder,
                distro=config.distro,
                executable=config.executable,
            )
            if config.enabled
            else None
        )
    except (ValueError, TypeError, AttributeError):
        parser.error(
            f"Invalid settings. Compare {folder / 'config.toml'} with config.example.toml."
        )
    if args.doctor:
        print(f"Settings: {folder}\nModel: {MODEL}\nSpeech: {config.mode}")
        for key in CREDENTIALS if config.mode == "elevenlabs" else CREDENTIALS[:1]:
            print(key, "present" if credential(key) else "missing")
        print("Wake profile:", "present" if (folder / "wake.json").exists() else "not enrolled")
        print("NOCA:", f"{jobs.sandbox} / {jobs.target}" if jobs else "disabled")
        return
    meter = Meter(folder, config.monthly_usd)
    try:
        asyncio.run(Window(tk.Tk(), config, folder, meter, jobs).run())
    finally:
        meter.close()
