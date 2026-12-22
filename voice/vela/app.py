# SPDX-License-Identifier: Apache-2.0
"""Desktop entry point. The window and the async controller share one event loop."""

import argparse
import asyncio
import sys
from uuid import uuid4
import webbrowser
import tkinter as tk

from .audio import Audio
from .controller import Controller
from .jobs import Jobs, valid_instruction
from .lite_jobs import LiteJobs
from .plan import Plan, MANAGE
from .plan_auth import PlanAuth, PlanError
from .plan_ui import PlanPanel
from .settings import CREDENTIALS, MODEL, Settings, credential, directory, save_credentials
from .standard import PlanJobs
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
        self.folder = folder
        self.plan = self.panel = self.click_task = None
        self.using_plan = config.uses_plan
        self.engine = "NOCA Lite" if config.lite else "NOCA Standard"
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
        line = row(base, 6)
        button(line, "ChatGPT plan", self.show_plan)
        button(line, "Manage usage", lambda: webbrowser.open(MANAGE))
        self.route = label(base, "", 9, SUB, wraplength=515)
        self.route.pack(fill="x", pady=(5, 0))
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
            "Use ChatGPT plan for text without voice charges. "
            "For voice, choose Learn Vela or press F8 and wait for the tone. "
            "Press Esc before changing modes. Use a headset to avoid echo."
        )
        self.joblabel = label(base, "Desktop controls off", 10, SUB, wraplength=520)
        self.joblabel.pack(fill="x", pady=(12, 0))
        self.update_plan()
        if jobs:
            self.joblabel.configure(text=f"{self.engine}   /   {jobs.sandbox}   /   {jobs.target}")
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
            if not config.lite:
                taskbar = row(base, 6)
                self.goal = tk.Entry(taskbar, font=("Segoe UI", 10), relief="flat", width=40)
                self.goal.pack(side="left", fill="both", expand=True, padx=(0, 6))
                self.goal.bind("<Return>", lambda _: self.submit())
                button(taskbar, "Review task", self.submit, True)
            controls = row(base, 4)
            if config.lite:
                button(controls, "Check report", lambda: self.check("report_visible"))
                button(controls, "Check version", lambda: self.check("app_version"))
            for name in (
                ("Result", "Stop")
                if config.lite
                else ("Status", "Result", "Pause", "Resume", "Stop")
            ):
                button(controls, name, lambda op=name: self.controller.control("job_" + op.lower()))
        self.cost = label(base, "", 9, SUB)
        self.cost.pack(fill="x", pady=(10, 0))
        win.bind("<F8>", lambda _: self.controller.begin("talk"))
        win.bind("<F9>", lambda _: self.quiet())
        win.bind("<Escape>", lambda _: self.controller.mute())

    def update_plan(self):
        if self.using_plan:
            if self.plan and self.plan.limited:
                text = (
                    "ChatGPT limit reached   /   Manage usage, then refresh models before retrying"
                )
            elif self.plan and self.plan.ready:
                text = (
                    f"Using ChatGPT plan for {self.engine}   /   "
                    + self.plan.choices[self.plan.model]
                )
            else:
                text = f"{self.engine}   /   Open ChatGPT plan to connect or refresh models"
        elif self.config.enabled:
            text = "NOCA Standard   /   Configured router provider. Separate charges can apply."
        else:
            text = f"{self.engine} off   /   Use ChatGPT plan for an optional text request"
        self.route.configure(text=text)

    def check_pending(self):
        return bool(
            self.controller.dispatched
            or (isinstance(self.controller.jobs, PlanJobs) and self.controller.jobs.connected)
            or self.dialog
            or (self.click_task and not self.click_task.done())
        )

    def show_plan(self):
        try:
            if not self.panel:
                self.plan = Plan(PlanAuth(self.folder), self.say)
                self.panel = PlanPanel(self)
            self.panel.open()
        except PlanError as exc:
            self.say(str(exc))

    async def inspect(self, scenario, png):
        if not self.using_plan or not self.plan:
            raise PlanError("ChatGPT plan not configured.")
        try:
            return await self.plan.inspect(scenario, png)
        finally:
            self.update_plan()

    def check(self, scenario):
        if not self.using_plan or self.check_pending():
            return
        if self.controller.worker and not self.controller.worker.done():
            self.say("Press Esc to mute before running a desktop check without voice.")
            return
        self.click_task = asyncio.create_task(self._manual_check(scenario))

    async def _manual_check(self, scenario):
        if await self.confirm(scenario):
            self.job({"message": "Checking the demo desktop using your ChatGPT plan…"})
            result = await self.controller.jobs.execute(
                "demo_check", scenario=scenario, request_id=uuid4().hex
            )
            self.job(result)
            self.update_plan()

    def submit(self):
        if self.config.lite or self.check_pending():
            self.say("Finish or stop the active request first.")
            return
        if self.controller.worker and not self.controller.worker.done():
            self.say("Press Esc to mute before typing a task.")
            return
        goal = self.goal.get()
        if not valid_instruction(goal):
            self.say("Type one desktop task of up to 1,500 printable characters.")
            return
        self.click_task = asyncio.create_task(self._manual_task(goal.strip()))

    async def _manual_task(self, goal):
        if await self.confirm("desktop_task", goal):
            self.job({"message": "Checking the NOCA Standard sandbox…"})
            result = await self.controller.jobs.execute(
                "desktop_task", instruction=goal, request_id=uuid4().hex
            )
            if result["state"] == "starting":
                self.goal.delete(0, "end")
            self.say(result["message"])
            self.job(result)
            self.update_plan()

    def provider_notice(self, message):
        self.say(message)
        self.update_plan()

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

    async def confirm(self, scenario, instruction=None):
        if self.dialog or (self.panel and self.panel.view):
            return False
        task = scenario == "desktop_task"
        if task and (not valid_instruction(instruction) or self.config.lite):
            return False
        notice = "NOCA sends the task and desktop observations to its configured model provider. Charges may apply. "
        if self.using_plan:
            if not self.plan or not self.plan.ready:
                self.update_plan()
                self.say("Open ChatGPT plan to connect or refresh models. No screenshot was taken.")
                return False
            account = next(a for a in self.plan.auth.accounts if a["client_id"] == self.plan.owner)
            scope = (
                "one screenshot"
                if self.config.lite
                else "the task, screenshots and tool history for planning and execution"
            )
            notice = (
                f"Send {scope} to OpenAI using the ChatGPT plan for {account['email']} "
                f"({self.plan.owner[-6:]}, {self.plan.model}). "
            )
            if not self.config.lite:
                notice += (
                    "This enables the dedicated router for up to 60 model calls or 20 minutes. "
                )
        if task:
            notice += (
                "The task appears in process arguments. NOCA keeps task history and artifacts. "
                "Review action approvals in NOCA. Keep secrets and patient data out. "
            )
        else:
            notice += "NOCA retains the screenshot. "
        prompt = tk.Toplevel(self.win, bg=CARD, padx=20, pady=18)
        self.dialog = prompt
        self.decision = asyncio.get_running_loop().create_future()
        prompt.title("Review NOCA request")
        prompt.transient(self.win)
        prompt.protocol("WM_DELETE_WINDOW", self.dismiss)
        prompt.bind("<Escape>", lambda _: self.controller.mute())
        expiry = (
            90 if task and not self.controller.session else min(12, self.config.idle_seconds - 1)
        )
        action = "Check for a demo report" if scenario == "report_visible" else "Check app version"
        label(prompt, "Review Standard task" if task else action, 14, MINT, True).pack(fill="x")
        if task:
            from tkinter.scrolledtext import ScrolledText

            review = ScrolledText(prompt, height=6, width=56, wrap="word", font=("Segoe UI", 10))
            review.insert("1.0", instruction)
            review.configure(state="disabled")
            review.pack(fill="x", pady=10)
        label(
            prompt,
            f"{self.config.sandbox}  /  {self.config.target}\n\n"
            f"{notice}"
            f"Use a test desktop with synthetic data only. This request expires in {expiry} seconds.",
            wraplength=470 if task else 365,
        ).pack(fill="x")
        choices = row(prompt)
        button(choices, "Decline", self.dismiss)
        button(
            choices, "Start task" if task else "Run this check", lambda: self.dismiss(True), True
        )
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
            if self.click_task and not self.click_task.done():
                self.click_task.cancel()
                await asyncio.gather(self.click_task, return_exceptions=True)
            if self.panel:
                await self.panel.shutdown()
            await self.controller.shutdown()
            if isinstance(self.controller.jobs, PlanJobs):
                await self.controller.jobs.close()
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
        jobs = None
        if config.enabled:
            options = dict(distro=config.distro, executable=config.executable)
            if config.lite:

                async def inspect(scenario, png):
                    return await window.inspect(scenario, png)

                jobs = LiteJobs(config.sandbox, config.target, folder, **options, infer=inspect)
            elif config.uses_plan:
                jobs = PlanJobs(
                    config.sandbox,
                    config.target,
                    folder,
                    **options,
                    get_plan=lambda: window.plan,
                    notify=lambda text: window.provider_notice(text),
                )
            else:
                jobs = Jobs(config.sandbox, config.target, folder, **options)
    except (ValueError, TypeError, AttributeError):
        parser.error(
            f"Invalid settings. Compare {folder / 'config.toml'} with config.example.toml."
        )
    if args.doctor:
        print(f"Settings: {folder}\nModel: {MODEL}\nSpeech: {config.mode}")
        for key in CREDENTIALS if config.mode == "elevenlabs" else CREDENTIALS[:1]:
            print(key, "present" if credential(key) else "missing")
        print("Wake profile:", "present" if (folder / "wake.json").exists() else "not enrolled")
        engine = "Lite" if config.lite else "Standard"
        provider = "ChatGPT plan" if config.uses_plan else "configured router"
        print(
            "NOCA:",
            f"{engine} / {provider} / {jobs.sandbox} / {jobs.target}"
            if jobs
            else f"{engine} (disabled)",
        )
        return
    meter = Meter(folder, config.monthly_usd)
    try:
        window = Window(tk.Tk(), config, folder, meter, jobs)
        asyncio.run(window.run())
    finally:
        meter.close()
