"""First-run and ongoing configuration over the private operator client."""

from pydantic import SecretStr
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Select, Static

from .configuration import BridgeEdit, Configuration, Connection, PresetEdit
from .control import Client, ControlError, PresetSettings


class KeyInput(Input):
    # Password mode masks rendering, not clipboard actions or value-bearing messages.
    def __init__(self, placeholder: str):
        super().__init__(placeholder=placeholder, password=True, compact=True, id="key")
        self.disable_messages(Input.Changed, Input.Submitted, Input.Blurred)

    def on_unmount(self):
        self.clear()

    def action_copy(self):
        pass

    def action_cut(self):
        self.delete_selection()


class Editor(ModalScreen[str]):
    AUTO_FOCUS = "Input"
    BINDINGS = [("escape", "back", "Cancel")]

    def __init__(self, config: Configuration, client: Client, name: str | None, kind: str):
        super().__init__()
        self.config = config
        self.client = client
        self.original = name
        self.heading = ("Edit " if name else "New ") + kind

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog editor"):
            yield Label(self.heading, classes="heading")
            with VerticalScroll():
                with Horizontal(classes="field"):
                    yield Label("Name")
                    yield Input(self.original, id="name", disabled=self.original is not None, compact=True)
                yield from self.fields()
            yield Static("Applies to future invitations only.", id="feedback", markup=False)
            with Horizontal(classes="actions"):
                yield Button("Cancel", id="cancel")
                yield Button("Save", id="save", variant="primary")

    def text(self, field: str) -> str:
        return self.query_one("#" + field, Input).value.strip()

    @on(Button.Pressed, "#cancel")
    def action_back(self):
        self.dismiss()

    @on(Button.Pressed, "#save")
    async def save(self):
        try:
            edit = self.edit(self.original or self.text("name"))
            await self.client.save(edit)
        except ControlError as exc:
            feedback = self.query_one("#feedback", Static)
            feedback.add_class("error")
            feedback.update(str(exc))
        else:
            self.dismiss(edit.name)


class BridgeForm(Editor):
    def __init__(self, config: Configuration, client: Client, bridge: Connection | None):
        super().__init__(config, client, bridge.name if bridge else None, "bridge")
        self.bridge = bridge

    def fields(self) -> ComposeResult:
        with Horizontal(classes="field"):
            yield Label("Launcher origin")
            yield Input(
                self.bridge.origin if self.bridge else "", "https://pc.example", id="origin", compact=True
            )
        with Horizontal(classes="field"):
            yield Label("API key")
            yield KeyInput("Leave blank to keep existing key" if self.bridge else "Private launcher key")
        yield Static(
            "Use HTTPS or loopback HTTP, without /v1. Changing the origin requires a new key.",
            classes="muted",
        )
        if self.bridge:
            users = [p.source for p in self.config.presets if p.bridge == self.bridge.name]
            yield Static("Used by: " + (", ".join(users) or "no presets"), markup=False)

    def edit(self, name: str) -> BridgeEdit:
        key = self.query_one(KeyInput)
        secret = SecretStr(key.value) if key.value else None
        return BridgeEdit(
            revision=self.config.revision,
            name=name,
            create=self.bridge is None,
            origin=self.text("origin"),
            key=secret,
        )


class PresetForm(Editor):
    def __init__(self, config: Configuration, client: Client, preset: PresetSettings | None):
        super().__init__(config, client, preset.source if preset else None, "Pi preset")
        self.preset = preset

    def fields(self) -> ComposeResult:
        preset = self.preset
        bound = preset and preset.origin
        with Horizontal(classes="field"):
            yield Label("Public title")
            yield Input(preset.title if preset else "", "Defaults to name", id="title", compact=True)
        options = [("Scripted demo · no inference", "scripted")]
        selected = "scripted"
        if bound and preset.bridge is None:
            options.append((Text(f"Inline · {preset.origin}"), "inline"))
            selected = "inline"
        for bridge in self.config.bridges:
            choice = "named:" + bridge.name
            options.append((Text(f"{bridge.name} · {bridge.origin}"), choice))
            if (preset and preset.bridge == bridge.name) or (not preset and len(self.config.bridges) == 1):
                selected = choice
        with Horizontal(classes="field"):
            yield Label("Inference")
            yield Select(options, value=selected, allow_blank=False, id="inference", compact=True)
        with Vertical(id="model-settings"):
            for field, title, hint, initial in (
                ("model", "Model ID", "Exact launcher preset ID", preset.model if bound else ""),
                ("label", "Public model label", "Local model", preset.label if bound else ""),
                (
                    "context",
                    "Context window",
                    "8192–1048576 tokens",
                    str(preset.context_window) if bound else "",
                ),
                (
                    "maximum",
                    "Max output",
                    "1–32768, below context window",
                    str(preset.max_tokens) if bound else "",
                ),
            ):
                with Horizontal(classes="field"):
                    yield Label(title)
                    yield Input(initial, hint, id=field, compact=True)
        with Horizontal(classes="field"):
            yield Label("HTTPS hosts")
            yield Input(
                ", ".join(preset.hosts) if preset else "",
                "Blank: offline · comma-separated names",
                id="hosts",
                compact=True,
            )
        with Horizontal(classes="field"):
            yield Label("Deny IPv4 ranges")
            yield Input(
                ", ".join(preset.deny_ipv4) if preset else "",
                "Optional CIDRs, comma-separated",
                id="deny",
                compact=True,
            )
        with Horizontal(classes="field", id="permissions"):
            yield Label("Guest root")
            yield Select(
                [("Disabled", False), ("Enabled", True)],
                value=bool(preset and preset.allow_root),
                allow_blank=False,
                compact=True,
                id="root",
            )
        with Horizontal(classes="field"):
            yield Label("Inbox and Outbox")
            yield Select(
                [("Remove with guest", False), ("Keep after guest removal", True)],
                value=bool(preset and preset.retain_files),
                allow_blank=False,
                compact=True,
                id="retain",
            )

    @on(Select.Changed, "#inference")
    def show_model(self, event):
        self.query_one("#model-settings").display = event.value != "scripted"

    def number(self, field: str) -> int | None:
        text = self.text(field)
        if not text:
            return None
        if not text.isdecimal() or len(text) > 7:
            raise ControlError("Enter token limits as whole numbers, without commas.")
        return int(text)

    def entries(self, field: str) -> tuple[str, ...]:
        text = self.text(field)
        return tuple(item.strip() for item in text.split(",")) if text else ()

    def edit(self, name: str) -> PresetEdit:
        inference = self.query_one("#inference", Select).value
        model = {}
        if inference != "scripted":
            model = dict(
                inference="bridge",
                bridge=None if inference == "inline" else inference.removeprefix("named:"),
                model=self.text("model"),
                label=self.text("label") or None,
                context_window=self.number("context"),
                max_tokens=self.number("maximum"),
            )
        return PresetEdit(
            revision=self.config.revision,
            name=name,
            create=self.preset is None,
            title=self.text("title") or None,
            allow_root=self.query_one("#root", Select).value,
            retain_files=self.query_one("#retain", Select).value,
            hosts=self.entries("hosts"),
            deny_ipv4=self.entries("deny"),
            **model,
        )


class Setup(ModalScreen[Editor]):
    BINDINGS = [("escape", "back", "Close")]

    def __init__(self, config: Configuration, client: Client):
        super().__init__()
        self.config = config
        self.client = client

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog", id="setup-menu"):
            yield Label("Workspace setup", classes="heading")
            if not self.config.presets:
                if self.config.bridges:
                    yield Static("Create a Pi preset and enter the exact launcher model ID.")
                else:
                    yield Static(
                        "Connect a launcher, then create a Pi preset. For a scripted demo, skip the bridge."
                    )
            with Horizontal(classes="actions"):
                yield Button("New bridge", id="new-bridge")
                yield Button("New preset", id="new-preset", variant="primary")
            entries = [(Text(f"Preset · {p.source}"), p) for p in self.config.presets]
            entries.extend((Text(f"Bridge · {b.name} · {b.origin}"), b) for b in self.config.bridges)
            if entries:
                with Horizontal(id="existing"):
                    yield Select(entries, allow_blank=False, id="entry")
                    yield Button("Edit", id="edit")
            with Horizontal(classes="actions"):
                yield Button("Close", id="close-setup")

    def on_mount(self):
        if self.config.bridges and not self.config.presets:
            self.query_one("#new-preset", Button).focus()

    @on(Button.Pressed, "#close-setup")
    def action_back(self):
        self.dismiss()

    @on(Button.Pressed, "#new-bridge")
    def new_bridge(self):
        self.dismiss(BridgeForm(self.config, self.client, None))

    @on(Button.Pressed, "#new-preset")
    def new_preset(self):
        self.dismiss(PresetForm(self.config, self.client, None))

    @on(Button.Pressed, "#edit")
    def edit(self):
        item = self.query_one("#entry", Select).value
        if isinstance(item, Connection):
            self.dismiss(BridgeForm(self.config, self.client, item))
        elif isinstance(item, PresetSettings):
            self.dismiss(PresetForm(self.config, self.client, item))
