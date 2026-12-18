"""Terminal administration over the private operator API."""

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Footer, Label, Static, Tab, Tabs

from .control import Client, ControlError, Inspection, Issued, PresetSettings
from .forms import PresetForm, Setup


class Dialog(ModalScreen[bool]):
    BINDINGS = [("escape", "dismiss", "Back")]

    def __init__(self, title: str, body: str, confirm: str = ""):
        super().__init__()
        self.heading = title
        self.body = body
        self.confirm = confirm

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label(self.heading, markup=False, classes="heading")
            with VerticalScroll():
                yield Static(self.body, markup=False, id="detail")
            with Horizontal(classes="actions"):
                yield Button("Cancel" if self.confirm else "Close", id="back")
                if self.confirm:
                    yield Button(self.confirm, variant="error", id="confirm")

    def action_dismiss(self):
        self.dismiss(False)

    @on(Button.Pressed)
    def finish(self, event: Button.Pressed):
        self.dismiss(event.button.id == "confirm")


class InvitationKey(ModalScreen):
    BINDINGS = [("escape", "dismiss", "Close")]

    def __init__(self, issued: Issued):
        super().__init__()
        self.issued = issued

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog", id="receipt"):
            yield Label("Private invitation key", classes="heading")
            yield Static(self.issued.token, id="token", markup=False)
            yield Static("Use this key in the link builder. It won't be shown again.")
            yield Static(f"Operator ID: {self.issued.id}", classes="muted")
            with Horizontal(classes="actions"):
                yield Button("Close", id="done")
                yield Button("Copy key", variant="primary", id="copy")

    @on(Button.Pressed, "#copy")
    def copy_key(self):
        self.app.copy_to_clipboard(self.issued.token)
        self.notify("Copy requested. Check that your terminal supports clipboard access.")

    @on(Button.Pressed, "#done")
    def action_dismiss(self):
        self.dismiss()


def value(item):
    if item is None:
        return "—"
    if isinstance(item, tuple):
        return ", ".join(map(str, item)) or "—"
    if isinstance(item, bool):
        return "yes" if item else "no"
    return str(item)


def describe(item: Inspection | PresetSettings) -> str:
    lines = []
    if isinstance(item, Inspection):
        lines.extend([f"ID: {item.id}", f"State: {item.state} · {drift_name(item)}", ""])
        if item.changes:
            lines.append("Changes (issued → current)")
            for change in item.changes:
                lines.append(f"  {change.field}: {value(change.issued)} → {value(change.current)}")
            lines.append("")
        lines.append("Issued settings")
        settings = item.settings
    else:
        settings = item
    if isinstance(settings, PresetSettings):
        lines.extend(
            [
                f"Preset: {value(settings.source)} · {settings.title}",
                f"Harness: {settings.harness} · Root: {value(settings.allow_root)} · Retain files: {value(settings.retain_files)}",
                f"Network: {settings.network}",
            ]
        )
        if settings.network == "proxy":
            lines.extend(
                [f"Allowed hosts: {value(settings.hosts)}", f"Denied IPv4: {value(settings.deny_ipv4)}"]
            )
        lines.append(f"Inference: {settings.inference} · {settings.label}")
        if settings.origin:
            lines.extend(
                [
                    f"Bridge: {settings.bridge or 'inline'} · {settings.origin}",
                    f"Key file: {settings.key_file}",
                ]
            )
        lines.extend(
            [
                f"Model: {settings.model}",
                f"Context: {settings.context_window:,} · Max output: {settings.max_tokens:,}",
            ]
        )
    else:
        lines.append(f"Existing Devbox: {settings.instance} · Policy not managed here")
    if settings.labels:
        lines.append("Display labels")
        lines.extend(f"  {key}: {val}" for key, val in settings.labels)
    return "\n".join(lines)


def drift_name(record: Inspection) -> str:
    return record.drift.replace("_", " ").capitalize()


def source(record: Inspection) -> str:
    settings = record.settings
    if isinstance(settings, PresetSettings):
        return settings.source or settings.title
    return settings.instance


class Console(App):
    TITLE = "Agentpass"
    CSS_PATH = "tui.tcss"
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        ("1", "view('sessions')", "Sessions"),
        ("2", "view('invitations')", "Invitations"),
        ("3", "view('presets')", "Presets"),
        ("r", "refresh_data", "Refresh"),
        ("q", "quit", "Quit"),
    ]

    def __init__(self):
        super().__init__()
        self.client = Client()
        self.items = ()
        self.view = ""
        self.first_view = True

    def compose(self) -> ComposeResult:
        with Horizontal(id="banner"):
            yield Label("Agentpass", id="brand")
            yield Label("Connecting…", id="status", markup=False)
        yield Tabs(
            Tab("Sessions", id="sessions"), Tab("Invitations", id="invitations"), Tab("Presets", id="presets")
        )
        yield DataTable(cursor_type="row", zebra_stripes=True)
        yield Static(id="empty", markup=False)
        with Horizontal(classes="actions"):
            yield Button("Inspect", id="inspect")
            yield Button("Issue invitation", id="issue", variant="primary")
            yield Button("Revoke", id="retire", variant="error")
            yield Button("Check bridge", id="check")
            yield Button("Setup", id="setup")
            yield Button("Reload config", id="reload")
        yield Footer()

    def on_mount(self):
        self.set_interval(3, self.action_refresh_data)

    @on(Button.Pressed, "#setup")
    def open_setup(self):
        self.setup()

    @work(group="setup", exclusive=True)
    async def setup(self, first_run=False):
        while True:
            try:
                config = await self.client.configuration()
            except ControlError as exc:
                if not first_run:
                    self.notify(str(exc), severity="error")
                return
            if first_run and (config.presets or isinstance(self.screen, ModalScreen)):
                return
            first_run = False
            editor = await self.push_screen_wait(Setup(config, self.client))
            if editor is None:
                break
            saved = await self.push_screen_wait(editor)
            if saved and isinstance(editor, PresetForm):
                self.action_view("presets")
                await self.action_refresh_data()
                for row, preset in enumerate(self.items):
                    if isinstance(preset, PresetSettings) and preset.source == saved:
                        self.query_one(DataTable).move_cursor(row=row, animate=False)
                        break
                self.notify("Preset saved")
                return
            if saved:
                self.notify("Bridge saved")
        await self.action_refresh_data()

    def action_view(self, view: str):
        self.query_one(Tabs).active = view

    @on(Tabs.TabActivated)
    async def change_view(self):
        self.query_one(DataTable).focus()
        await self.action_refresh_data()

    async def action_refresh_data(self):
        if isinstance(self.screen, ModalScreen):
            return
        view = self.query_one(Tabs).active
        queries = {
            "invitations": self.client.list_invitations,
            "sessions": self.client.list_sessions,
            "presets": self.client.presets,
        }
        try:
            capacity = await self.client.capacity()
            items = await queries[view]()
        except ControlError as exc:
            status, items = str(exc), ()
        else:
            status = (
                f"Sessions {capacity.active}/{capacity.max_sessions}   "
                f"Provisioning {capacity.provisioning}/{capacity.max_provisioning}"
            )
        if isinstance(self.screen, ModalScreen) or view != self.query_one(Tabs).active:
            return
        self.query_one("#status", Label).update(status)
        if view == self.view and items == self.items:
            # A renamed bridge with the same binding is equal for drift but not for display.
            self.items = items
            return
        self.render_rows(view, items)
        if self.first_view:
            self.first_view = False
            self.setup(first_run=True)

    def render_rows(self, view, items):
        table = self.query_one(DataTable)
        selected = None
        if view == self.view and table.row_count:
            selected = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
        table.clear(columns=True)
        self.view, self.items = view, items
        presets = view == "presets"
        if presets:
            table.add_columns("Preset", "Model", "Network", "Root", "Retain")
        else:
            table.add_columns("ID", "Source", "State", "Settings")
        for row, item in enumerate(items):
            if presets:
                key = item.source
                table.add_row(
                    Text(key),
                    Text(item.model),
                    item.network,
                    value(item.allow_root),
                    value(item.retain_files),
                    key=key,
                )
            else:
                key = item.id
                color = {"changed": "yellow", "source_missing": "red", "current": "green"}.get(item.drift, "")
                table.add_row(
                    key[:10], Text(source(item)), item.state, Text(drift_name(item), style=color), key=key
                )
            if key == selected:
                table.move_cursor(row=row, animate=False)
        table.display = bool(items)
        empty = self.query_one("#empty", Static)
        empty.display = not items
        empty.update(
            {
                "sessions": "No sessions yet. Issue an invitation from Presets to get started.",
                "invitations": "No pending invitations. Select a preset to issue one.",
                "presets": "No presets configured. Choose Setup to create one.",
            }[view]
        )
        self.query_one("#inspect", Button).disabled = not items
        self.query_one("#issue", Button).disabled = presets and not items
        self.query_one("#issue", Button).label = "Issue key" if presets else "Choose preset"
        retire = self.query_one("#retire", Button)
        self.query_one("#check", Button).display = presets
        retire.display = not presets
        retire.label = "Revoke" if view == "invitations" else "Terminate"
        self.update_actions()

    def selection(self):
        if self.items and self.view == self.query_one(Tabs).active:
            return self.items[self.query_one(DataTable).cursor_row]
        return None

    @on(DataTable.RowHighlighted)
    def update_actions(self):
        item = self.selection()
        self.query_one("#check", Button).disabled = not isinstance(item, PresetSettings) or not item.origin
        self.query_one("#retire", Button).disabled = not isinstance(item, Inspection) or item.state in (
            "terminating",
            "terminated",
        )

    @on(DataTable.RowSelected)
    @on(Button.Pressed, "#inspect")
    def inspect_item(self):
        if item := self.selection():
            self.push_screen(
                Dialog("Preset details" if self.view == "presets" else "Workspace details", describe(item))
            )

    @on(Button.Pressed, "#issue")
    async def issue(self):
        if self.view != "presets":
            self.action_view("presets")
            return
        item = self.selection()
        if isinstance(item, PresetSettings):
            try:
                receipt = await self.client.issue(item.source)
            except ControlError as exc:
                self.notify(str(exc), severity="error")
            else:
                self.push_screen(InvitationKey(receipt), lambda _: self.action_view("invitations"))

    @on(Button.Pressed, "#retire")
    def retire(self):
        item = self.selection()
        if not isinstance(item, Inspection):
            return
        pending = item.state == "pending"
        action = "Revoke" if pending else "Terminate"
        operation = self.client.revoke if pending else self.client.terminate
        message = f"{source(item)}\nID: {item.id}\n\n"
        message += (
            "The invitation will stop working."
            if pending
            else "Access will end immediately. Managed guests will be removed."
        )
        self.push_screen(
            Dialog(action + " access?", message, action), lambda ok: self.apply(ok, operation, item.id)
        )

    @on(Button.Pressed, "#check")
    def check(self):
        item = self.selection()
        if isinstance(item, PresetSettings) and item.origin:
            self.check_bridge(item.source)

    @work(exclusive=True, group="diagnostics")
    async def check_bridge(self, name):
        self.notify("Checking bridge catalog…")
        try:
            result = await self.client.check_bridge(name)
        except ControlError as exc:
            self.notify(str(exc), severity="error")
            return
        message = {
            "listed": "Model listed. This checks the catalog, not inference capacity.",
            "missing": "Model not listed. Check the exact preset ID and key permissions.",
            "denied": "Access denied. Check the bridge credential.",
            "unreachable": "Cannot reach the bridge. Check the origin, TLS and any tunnel.",
            "unavailable": "The bridge did not serve the model catalog.",
            "invalid": "The catalog was malformed or too large.",
        }[result.status]
        if isinstance(self.screen, ModalScreen):
            # Don't steal keyboard focus from a form while the operator is entering a key.
            self.notify(message, title="Bridge check")
        else:
            self.push_screen(Dialog("Bridge check", f"{result.origin}\nModel: {result.model}\n\n{message}"))

    @on(Button.Pressed, "#reload")
    def reload_catalog(self):
        self.push_screen(
            Dialog("Reload configuration?", "Apply local file changes to future invitations only.", "Reload"),
            lambda ok: self.apply(ok, self.client.reload),
        )

    @work
    async def apply(self, confirmed, operation, *args):
        if confirmed:
            try:
                await operation(*args)
            except ControlError as exc:
                self.notify(str(exc), severity="error")
            else:
                self.notify("Done")
            self.call_later(self.action_refresh_data)


def main():
    Console().run()
