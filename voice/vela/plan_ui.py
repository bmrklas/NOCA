# SPDX-License-Identifier: Apache-2.0
"""User-initiated ChatGPT account, model and usage controls for the desktop app."""

import asyncio
import tkinter as tk
from tkinter import ttk
import webbrowser

from .plan import MANAGE
from .plan_auth import PlanError


class PlanPanel:
    def __init__(self, window):
        self.parent, self.plan = window, window.plan
        self.auth = self.plan.auth
        self.pending = None
        self.view = None
        self.marker = window.folder / "plan-welcome-v1"

    def open(self):
        if self.view:
            self.view.lift()
            return
        if self.parent.check_pending():
            self.parent.say("Finish or stop the desktop task before switching ChatGPT accounts.")
            return
        self.parent.controller.mute()
        win = self.view = tk.Toplevel(self.parent.win, padx=18, pady=15)
        win.title("Vela   /   ChatGPT plan")
        win.transient(self.parent.win)
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", lambda _: self.close())
        win.grab_set()
        ttk.Label(win, text="Use your ChatGPT plan", font=("Segoe UI", 15, "bold")).pack(anchor="w")
        ttk.Label(
            win,
            wraplength=490,
            text=(
                "Eligible requests use your ChatGPT plan or credits. "
                "Realtime voice and ElevenLabs are billed separately. "
                "Signing in does not change your configured desktop backend."
            ),
        ).pack(anchor="w", pady=(5, 12))
        self.status = tk.StringVar()
        self.account = ttk.Combobox(win, state="readonly", width=58)
        self.account.pack(fill="x")
        bar = ttk.Frame(win)
        bar.pack(fill="x", pady=7)
        self.buttons = []

        def add(container, text, action):
            widget = ttk.Button(container, text=text, command=lambda: self.launch(action))
            widget.pack(side="left", padx=(0, 5))
            self.buttons.append(widget)

        add(bar, "Continue with ChatGPT", self.login)
        add(bar, "Switch account", self.switch)
        add(bar, "Sign out active", self.logout)
        ttk.Label(win, textvariable=self.status, wraplength=490).pack(anchor="w", pady=6)
        self.models = ttk.Combobox(win, state="readonly", width=58)
        self.models.pack(fill="x")
        self.models.bind("<<ComboboxSelected>>", self.choose)
        bar = ttk.Frame(win)
        bar.pack(fill="x", pady=6)
        add(bar, "Refresh models", self.refresh)
        ttk.Button(bar, text="Manage usage", command=lambda: webbrowser.open(MANAGE)).pack(
            side="left"
        )
        ttk.Label(win, text="Optional text test  ·  sends only the text you enter").pack(
            anchor="w", pady=(10, 2)
        )
        self.prompt = ttk.Entry(win)
        self.prompt.insert(0, "Say hello to Vela in one sentence.")
        self.prompt.pack(fill="x", pady=4)
        bar = ttk.Frame(win)
        bar.pack(fill="x")
        add(bar, "Ask with plan", self.ask)
        ttk.Button(bar, text="Close", command=self.close).pack(side="right")
        self.message = tk.StringVar(
            value="Select an account or sign in. No test request runs automatically."
        )
        ttk.Label(win, textvariable=self.message, wraplength=490, justify="left").pack(
            anchor="w", pady=(10, 0)
        )
        self.render()

    def render(self):
        self.rows = self.auth.accounts
        values = [
            f"{i + 1}. {r['email']}  ·  {r['client_id'][-6:]}" for i, r in enumerate(self.rows)
        ]
        self.account["values"] = [*values, "Add another account or workspace"]
        current = next(
            (i for i, r in enumerate(self.rows) if r["client_id"] == self.auth.selected),
            len(values),
        )
        self.account.current(current)
        if self.auth.connected:
            self.status.set(f"Using ChatGPT plan  ·  {values[current]}")
        else:
            self.status.set("No active plan. Continue with ChatGPT to authorize plan usage.")
        self.slugs = list(self.plan.choices)
        self.models["values"] = [self.plan.choices[slug] for slug in self.slugs]
        if self.plan.model in self.slugs:
            self.models.current(self.slugs.index(self.plan.model))
        else:
            self.models.set("Refresh models to select an available model")
        self.parent.update_plan()

    def choose(self, _):
        if 0 <= self.models.current() < len(self.slugs):
            self.plan.pick(self.slugs[self.models.current()])
            self.parent.update_plan()

    def launch(self, action):
        if self.pending is None or self.pending.done():
            self.pending = asyncio.create_task(self.run(action))

    async def run(self, action):
        for widget in self.buttons + [self.models, self.account]:
            widget.configure(state="disabled")
        try:
            self.message.set("Working…")
            await action()
        except PlanError as exc:
            self.message.set(str(exc))
        except Exception:
            self.message.set("ChatGPT connection failed. Check sign-in and network access.")
        finally:
            if self.view:
                for widget in self.buttons:
                    widget.configure(state="normal")
                for widget in (self.models, self.account):
                    widget.configure(state="readonly")
                self.render()

    async def login(self):
        row = self.account.current()
        cid = self.rows[row]["client_id"] if 0 <= row < len(self.rows) else None
        self.message.set("Complete the OpenAI sign-in and permission request in your browser.")
        self.plan.reset()
        await self.auth.login(cid)
        if not self.marker.exists():
            self.welcome()
        await self.refresh()

    def welcome(self):
        win = tk.Toplevel(self.view, padx=18, pady=18)
        win.title("Vela")
        win.transient(self.view)
        ttk.Label(win, text="You're using your ChatGPT plan", font=("Segoe UI", 13, "bold")).pack()
        ttk.Label(
            win,
            text="Eligible requests use your ChatGPT allowance or credits. "
            "Manage usage in ChatGPT settings. Voice charges are separate.",
            wraplength=355,
        ).pack(pady=10)

        def ack():
            self.marker.touch()
            win.destroy()
            self.view.grab_set()

        ttk.Button(win, text="Got it", command=ack).pack()
        win.protocol("WM_DELETE_WINDOW", ack)
        win.grab_set()

    async def switch(self):
        i = self.account.current()
        if i < 0 or i >= len(self.rows) or not self.rows[i]["connected"]:
            raise PlanError("Choose Continue with ChatGPT to authorize that account.")
        self.auth.select(self.rows[i]["client_id"])
        self.plan.reset()
        await self.refresh()

    async def refresh(self):
        await self.plan.refresh()
        self.message.set(
            "Standard needs a model with images and function calls. Lite checks need images. "
            "Your selection lasts until you close Vela."
        )

    async def logout(self):
        self.plan.reset()
        await self.auth.logout()
        self.message.set("Signed out. The saved account can be reconnected later.")

    async def ask(self):
        row = self.account.current()
        if not 0 <= row < len(self.rows) or self.rows[row]["client_id"] != self.auth.selected:
            raise PlanError("Sign in or switch to the intended account before asking.")
        question = self.prompt.get().strip()
        if not 0 < len(question) <= 1500:
            raise PlanError("Enter a short question of up to 1,500 characters.")
        self.message.set((await self.plan.ask(question))[:600])

    def close(self):
        if self.pending and not self.pending.done():
            self.message.set("Finish this request or cancel sign-in in the browser first.")
            return
        if self.view:
            self.view.destroy()
            self.view = None

    async def shutdown(self):
        if self.pending and not self.pending.done():
            self.pending.cancel()
            await asyncio.gather(self.pending, return_exceptions=True)
