"""``u2pctl machine``: the connected Commodore computer."""

from typing import Annotated, Any

import typer

from ..client import UltimateClient
from ..fleet import DeviceEntry
from .common import get_app, planned

app = typer.Typer(
    help="Control the Commodore computer the Ultimate is plugged into.\n\n"
    "None of these restart the Ultimate's own firmware: that needs a power cycle.",
    no_args_is_help=True,
)


def _command(name: str, api: str, doc: str) -> None:
    def run(
        ctx: typer.Context,
        legacy: Annotated[
            bool,
            typer.Option(
                "--legacy",
                help="Use the TCP command socket (port 64) instead of REST.",
                hidden=api != "reset",
            ),
        ] = False,
    ) -> None:
        state = get_app(ctx)

        def act(client: UltimateClient, entry: DeviceEntry) -> dict[str, Any]:
            if state.dry_run:
                return planned(name)
            if legacy and api == "reset":
                with client.legacy() as socket_client:
                    socket_client.reset()
            else:
                client.machine(api)
            return {"done": name}

        state.each(
            act, lambda d: state.out.stdout.print(str(d), markup=False), mutating=doc.split(".")[0]
        )

    run.__doc__ = doc
    app.command(name)(run)


_command(
    "reset", "reset", "Reset the C64. The Ultimate keeps its settings and stays on the network."
)
_command(
    "reboot",
    "reboot",
    "Reset the C64 and re-initialise the cartridge. This does not restart the Ultimate's firmware.",
)
_command("pause", "pause", "Halt the C64's CPU until 'machine resume'.")
_command("resume", "resume", "Let a paused C64 continue.")
_command("poweroff", "poweroff", "Power off an Ultimate 64. Cartridges cannot do this.")
_command("menu", "menu_button", "Press the menu button: opens or closes the Ultimate menu.")
