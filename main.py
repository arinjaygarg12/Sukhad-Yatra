"""Rich CLI entrypoint for the pan-India multi-modal travel optimizer."""

from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table
from rich.text import Text

from config import (
    DEFAULT_DEST_RADIUS_KM,
    DEFAULT_DESTINATION_CITY,
    DEFAULT_ORIGIN_CITY,
    DEFAULT_ORIGIN_RADIUS_KM,
    FLIGHT_BOOKING_WINDOW_DAYS,
    LOCAL_TRANSFER_RATE_PER_KM,
    MAX_RAIL_PAIRS,
    MAX_TRAINS_TOTAL,
    PREFERENCE_WEIGHTS,
    TRAIN_BOOKING_WINDOW_DAYS,
)
from models import AvailabilityStatus, Hub, PreferenceMode, RouteOption, TransportMode
from optimizer import optimize_routes
from providers import get_flight_provider, get_hub_provider, get_train_provider


def format_duration(minutes: int) -> str:
    """Format duration in minutes as 'Xh Ym'."""
    hours, rem = divmod(minutes, 60)
    if hours == 0:
        return f"{rem}m"
    return f"{hours}h {rem:02d}m"


def format_status_text(status: AvailabilityStatus) -> Text:
    """Return a color-coded Rich Text badge for modern IRCTC/flight status."""
    kind = status.status_type
    if kind in {"AVL", "CNF"}:
        return Text(status.raw_label, style="bold green")
    if kind == "REGRET":
        return Text(status.raw_label, style="bold white on red")
    if kind == "RAC":
        return Text(status.raw_label, style="bold yellow")
    if kind in {"GNWL", "WL"} and status.waitlist_number <= 15:
        return Text(status.raw_label, style="bold yellow")
    if kind == "RLWL" and status.waitlist_number <= 8:
        return Text(status.raw_label, style="bold yellow")
    return Text(status.raw_label, style="bold red")


def parse_travel_date_input(raw_value: str, today: date | None = None) -> date:
    """Parse either YYYY-MM-DD or +N / N days ahead and validate against 0..180d."""
    ref = today or date.today()
    cleaned = raw_value.strip()

    if cleaned.startswith("+") or cleaned.isdigit():
        offset = int(cleaned.lstrip("+"))
        parsed = ref + timedelta(days=offset)
    else:
        parsed = date.fromisoformat(cleaned)

    days_ahead = (parsed - ref).days
    if days_ahead < 0:
        raise ValueError(f"Date {parsed.isoformat()} is in the past.")
    if days_ahead > FLIGHT_BOOKING_WINDOW_DAYS:
        raise ValueError(
            f"Date {parsed.isoformat()} is {days_ahead} days ahead "
            f"(max allowed: {FLIGHT_BOOKING_WINDOW_DAYS} days)."
        )
    return parsed


def resolve_travel_date(
    date_arg: str | None,
    days_ahead_arg: int | None,
    non_interactive: bool,
    console: Console,
    today: date | None = None,
) -> date:
    """Resolve the travel date from CLI flags or interactive prompt."""
    ref = today or date.today()
    if date_arg and days_ahead_arg is not None:
        raise ValueError("Specify either --date or --days-ahead, not both.")
    if date_arg is not None:
        return parse_travel_date_input(date_arg, today=ref)
    if days_ahead_arg is not None:
        return parse_travel_date_input(f"+{days_ahead_arg}", today=ref)

    default_date = ref + timedelta(days=1)
    if non_interactive or not sys.stdin.isatty():
        return default_date

    console.print(
        f"[dim]Booking windows from {ref.isoformat()}: "
        f"Trains up to {TRAIN_BOOKING_WINDOW_DAYS} days · "
        f"Flights up to {FLIGHT_BOOKING_WINDOW_DAYS} days[/]"
    )
    while True:
        raw = Prompt.ask(
            "[bold cyan]Travel date (YYYY-MM-DD or +days)[/]",
            default=default_date.isoformat(),
            console=console,
        )
        try:
            return parse_travel_date_input(raw, today=ref)
        except ValueError as exc:
            console.print(f"[bold red]Invalid date:[/] {exc}")


def _format_hub_summary(hubs: list[Hub], side: str) -> str:
    """Format a compact comma-separated list of hubs with their distance."""
    if not hubs:
        return "None"
    attr = "distance_from_origin_km" if side == "origin" else "distance_from_destination_km"
    parts = [f"{h.code} ({getattr(h, attr):.1f}km)" for h in hubs[:8]]
    if len(hubs) > 8:
        parts.append(f"+{len(hubs) - 8} more")
    return ", ".join(parts)


def build_summary_panel(
    origin_label: str,
    dest_label: str,
    travel_date: date,
    days_ahead: int,
    origin_radius_km: float,
    dest_radius_km: float,
    preference: PreferenceMode,
    mode_filter: TransportMode | None,
    max_budget: float | None,
    included_origins: list[Hub],
    included_dests: list[Hub],
    excluded_dests: list[Hub],
    warnings: list[str],
) -> Panel:
    """Build the top summary banner describing active search constraints."""
    weights = PREFERENCE_WEIGHTS[preference]
    train_status = (
        "[green]open (≤60d)[/]"
        if days_ahead <= TRAIN_BOOKING_WINDOW_DAYS
        else "[yellow]outside 60d ARP[/]"
    )
    nearest_outside_dest = ", ".join(
        f"{h.code} ({h.distance_from_destination_km:.1f}km)" for h in excluded_dests[:3]
    )
    lines = [
        f"[bold cyan]Route:[/] {origin_label}  →  {dest_label}",
        (
            f"[bold cyan]Date:[/] {travel_date.isoformat()} (+{days_ahead}d; trains {train_status}, flights ≤180d)   "
            f"[bold cyan]Radii:[/] origin ≤{origin_radius_km:g}km, dest ≤{dest_radius_km:g}km"
        ),
        (
            f"[bold cyan]Preference:[/] {preference} "
            f"(cost={weights['cost']:.0%}, time={weights['time']:.0%}, wl={weights['waitlist']:.0%})   "
            f"[bold cyan]Local Transfer:[/] Bus + Auto std. ₹{LOCAL_TRANSFER_RATE_PER_KM:g}/km"
        ),
        f"[bold cyan]Origin Hubs ({len(included_origins)}):[/] {_format_hub_summary(included_origins, 'origin')}",
        f"[bold cyan]Dest Hubs ({len(included_dests)}):[/] {_format_hub_summary(included_dests, 'destination')}",
    ]
    if nearest_outside_dest:
        lines.append(
            f"[dim]Nearest dest hubs outside {dest_radius_km:g}km: {nearest_outside_dest}[/]"
        )
    if mode_filter or max_budget is not None:
        filters: list[str] = []
        if mode_filter:
            filters.append(f"mode={mode_filter}")
        if max_budget is not None:
            filters.append(f"max_budget=₹{max_budget:,.0f}")
        lines.append(f"[bold cyan]Filters:[/] {', '.join(filters)}")
    for warning in warnings:
        lines.append(f"[bold yellow]Notice:[/] {warning}")

    return Panel(
        "\n".join(lines),
        title="[bold white]Pan-India Multi-Modal Journey Optimizer[/]",
        border_style="bright_blue",
        padding=(0, 1),
    )


def build_routes_table(routes: list[RouteOption]) -> Table:
    """Create a Rich comparison table for ranked 3-leg multi-modal routes."""
    table = Table(
        box=box.ROUNDED,
        header_style="bold bright_cyan",
        show_lines=True,
        padding=(0, 1),
    )
    table.add_column("#", justify="center", no_wrap=True)
    table.add_column("Corridor", justify="left", no_wrap=True)
    table.add_column("Service", justify="left", min_width=14, ratio=2)
    table.add_column("1st+Last", justify="right")
    table.add_column("Main", justify="right")
    table.add_column("Status", justify="center", no_wrap=True)
    table.add_column("Total", justify="right", style="bold", no_wrap=True)
    table.add_column("Time", justify="right", no_wrap=True)
    table.add_column("Score", justify="right", no_wrap=True)

    for route in routes:
        o_hub = route.origin_hub
        d_hub = route.dest_hub
        fm = route.first_mile_leg
        lm = route.last_mile_leg
        leg = route.transit_leg
        leg2 = route.connecting_leg
        if route.transfer_hub is not None and leg2 is not None:
            mid = route.transfer_hub
            corridor_cell = (
                f"[bold]{o_hub.code}→{mid.code}→{d_hub.code}[/]\n"
                f"[dim]{o_hub.distance_from_origin_km:.0f}km / {d_hub.distance_from_destination_km:.0f}km[/]"
            )
            service_cell = (
                f"[blue]RAIL 2-LEG[/] [bold]{leg.service_id}→{leg2.service_id}[/] · "
                f"{leg.cabin_or_class}+{leg2.cabin_or_class}\n"
                f"Via {mid.name} ({mid.code}) · wait {format_duration(route.transfer_buffer_minutes)}\n"
                f"[dim]{o_hub.name} ({leg.origin_hub_code}) {leg.departure_time}→{mid.name} ({mid.code}) {leg.arrival_time} | "
                f"{mid.name} ({mid.code}) {leg2.departure_time}→{d_hub.name} ({leg2.destination_code}) {leg2.arrival_time}[/]"
            )
            main_cost = leg.cost_inr + leg2.cost_inr
            main_dur = leg.duration_minutes + leg2.duration_minutes
            main_leg_cell = (
                f"₹{main_cost:,.0f}\n"
                f"[dim]{format_duration(main_dur)} +{route.transfer_buffer_minutes}m wait[/]"
            )
            status_cell = Text.assemble(
                format_status_text(leg.availability),
                (" / ", "dim"),
                format_status_text(leg2.availability),
            )
        else:
            mode_tag = "[blue]TRAIN[/]" if leg.mode == "rail" else "[magenta]FLIGHT[/]"
            corridor_cell = (
                f"[bold]{o_hub.code}→{d_hub.code}[/]\n"
                f"[dim]{o_hub.distance_from_origin_km:.0f}km / {d_hub.distance_from_destination_km:.0f}km[/]"
            )
            service_cell = (
                f"{mode_tag} [bold]{leg.service_id}[/] · {leg.cabin_or_class}\n"
                f"{leg.service_name}\n"
                f"[dim]{o_hub.name} ({leg.origin_hub_code}) {leg.departure_time} → {d_hub.name} ({leg.destination_code}) {leg.arrival_time}[/]"
            )
            main_leg_cell = (
                f"₹{leg.cost_inr:,.0f}\n"
                f"[dim]{format_duration(leg.duration_minutes)} +{route.buffer_minutes}m[/]"
            )
            status_cell = format_status_text(leg.availability)

        local_cost = fm.cost_inr + lm.cost_inr
        local_km = fm.road_distance_km + lm.road_distance_km
        local_min = fm.duration_minutes + lm.duration_minutes
        local_cell = (
            f"₹{local_cost:,.0f}\n"
            f"[dim]{fm.cost_inr:,.0f}+{lm.cost_inr:,.0f} · {local_km:.0f}km ({format_duration(local_min)})[/]"
        )
        total_time_cell = f"[bold]{format_duration(route.total_duration_minutes)}[/]"
        rank_style = "bold green" if route.rank == 1 else "bold"
        score_style = "green" if route.rank == 1 else "white"

        table.add_row(
            f"[{rank_style}]#{route.rank}[/]",
            corridor_cell,
            service_cell,
            local_cell,
            main_leg_cell,
            status_cell,
            f"₹{route.total_cost_inr:,.0f}",
            total_time_cell,
            f"[{score_style}]{route.score:.3f}[/]",
        )

    return table


def print_supported_cities(console: Console) -> None:
    """Display supported Indian cities from data/india_cities.csv."""
    cities = get_hub_provider().load_cities()
    table = Table(
        title="Supported Indian Cities (data/india_cities.csv)",
        box=box.SIMPLE_HEAVY,
        header_style="bold bright_cyan",
    )
    table.add_column("City", style="bold")
    table.add_column("State")
    table.add_column("Aliases")
    for city in cities:
        table.add_row(city.name, city.state, ", ".join(city.aliases) or "—")
    console.print(table)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for the pan-India optimizer."""
    parser = argparse.ArgumentParser(
        description="Optimize multi-modal 3-leg travel routes between major cities of India."
    )
    parser.add_argument(
        "--from",
        dest="origin_city",
        default=DEFAULT_ORIGIN_CITY,
        help=f"Origin Indian city or alias (default: {DEFAULT_ORIGIN_CITY})",
    )
    parser.add_argument(
        "--to",
        dest="dest_city",
        default=DEFAULT_DESTINATION_CITY,
        help=f"Destination Indian city or alias (default: {DEFAULT_DESTINATION_CITY})",
    )
    parser.add_argument(
        "--list-cities",
        action="store_true",
        help="List all supported cities from data/india_cities.csv and exit",
    )
    parser.add_argument(
        "--date",
        default=None,
        help="Travel date (YYYY-MM-DD or +N days; trains: 0-60d, flights: 0-180d)",
    )
    parser.add_argument(
        "--days-ahead",
        type=int,
        default=None,
        help="Plan N days ahead from today (0-60 for trains, 0-180 for flights)",
    )
    parser.add_argument(
        "--non-interactive",
        action="store_true",
        help="Skip interactive date prompt and default to tomorrow if --date is omitted",
    )
    parser.add_argument(
        "--radius",
        type=float,
        default=None,
        help="Override both origin and destination proximity radii in km",
    )
    parser.add_argument(
        "--origin-radius",
        type=float,
        default=DEFAULT_ORIGIN_RADIUS_KM,
        help=f"Maximum origin hub distance in km (default: {DEFAULT_ORIGIN_RADIUS_KM:g})",
    )
    parser.add_argument(
        "--dest-radius",
        type=float,
        default=DEFAULT_DEST_RADIUS_KM,
        help=f"Maximum destination hub distance in km (default: {DEFAULT_DEST_RADIUS_KM:g})",
    )
    parser.add_argument(
        "--preference",
        choices=["balanced", "cheapest", "fastest", "reliable"],
        default="balanced",
        help="Scoring priority preset (default: balanced)",
    )
    parser.add_argument(
        "--mode",
        choices=["all", "rail", "flight"],
        default="rail",
        help="Filter by transit mode (default: rail)",
    )
    parser.add_argument(
        "--max-budget",
        type=float,
        default=None,
        help="Optional maximum total door-to-door budget in INR",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=None,
        help="Show only the top N ranked routes",
    )
    parser.add_argument(
        "--max-pairs",
        type=int,
        default=MAX_RAIL_PAIRS,
        help=f"Maximum rail hub pairs to query per search (default: {MAX_RAIL_PAIRS})",
    )
    parser.add_argument(
        "--max-trains",
        type=int,
        default=MAX_TRAINS_TOTAL,
        help=f"Maximum candidate trains to check per search (default: {MAX_TRAINS_TOTAL})",
    )
    parser.add_argument(
        "--classes",
        default=None,
        help="Optional comma-separated train classes to check (e.g. SL or 3A,SL,2A)",
    )
    parser.add_argument(
        "--pace-20",
        action="store_true",
        help="Wait for the 10 req/min cooldown to check remaining trains up to --max-trains",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Force offline mock train/flight providers instead of live APIs",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the CLI optimizer and display the Rich comparison table."""
    args = parse_args(argv)
    console = Console()

    if args.list_cities:
        print_supported_cities(console)
        return 0

    origin_radius = args.radius if args.radius is not None else args.origin_radius
    dest_radius = args.radius if args.radius is not None else args.dest_radius

    try:
        travel_date = resolve_travel_date(
            date_arg=args.date,
            days_ahead_arg=args.days_ahead,
            non_interactive=args.non_interactive,
            console=console,
        )
    except ValueError as exc:
        console.print(f"[bold red]Invalid date:[/] {exc}")
        return 2

    mode_filter: TransportMode | None = None if args.mode == "all" else args.mode
    force_mock = True if args.mock else None
    cli_classes: tuple[str, ...] | None = None
    cli_max_classes: int | None = None
    if args.classes:
        parsed_classes = tuple(
            c.strip().upper() for c in args.classes.split(",") if c.strip()
        )
        if parsed_classes:
            cli_classes = parsed_classes
            cli_max_classes = len(parsed_classes)
    try:
        result = optimize_routes(
            origin_city=args.origin_city,
            destination_city=args.dest_city,
            travel_date=travel_date,
            origin_radius_km=origin_radius,
            dest_radius_km=dest_radius,
            preference=args.preference,
            mode_filter=mode_filter,
            max_budget_inr=args.max_budget,
            max_rail_pairs=args.max_pairs,
            max_trains_total=args.max_trains,
            pace_rate_limit=args.pace_20,
            preferred_classes=cli_classes,
            max_classes_per_train=cli_max_classes,
            strict_classes=bool(cli_classes),
            train_provider=get_train_provider(force_mock=force_mock),
            flight_provider=get_flight_provider(force_mock=force_mock),
        )
    except (ValueError, RuntimeError) as exc:
        console.print(f"[bold red]Error:[/] {exc}")
        return 2

    origin_label = (
        f"{result.origin_city.name}, {result.origin_city.state}"
        if result.origin_city.state
        else result.origin_city.name
    )
    dest_label = (
        f"{result.destination_city.name}, {result.destination_city.state}"
        if result.destination_city.state
        else result.destination_city.name
    )

    console.print(
        build_summary_panel(
            origin_label=origin_label,
            dest_label=dest_label,
            travel_date=travel_date,
            days_ahead=result.days_ahead,
            origin_radius_km=origin_radius,
            dest_radius_km=dest_radius,
            preference=args.preference,
            mode_filter=mode_filter,
            max_budget=args.max_budget,
            included_origins=result.included_origin_hubs,
            included_dests=result.included_dest_hubs,
            excluded_dests=result.excluded_dest_hubs,
            warnings=result.warnings,
        )
    )

    routes = result.routes[: args.top] if args.top else result.routes
    if not routes:
        console.print(
            "[bold yellow]No matching routes found.[/] "
            "Try increasing --origin-radius / --dest-radius, removing --max-budget, or setting --mode all."
        )
        return 0

    console.print(build_routes_table(routes))

    best = routes[0]
    console.print(
        f"[bold green]Best Match (#1):[/] {best.origin_hub.code} → {best.dest_hub.code} "
        f"via {best.transit_leg.service_id} ({best.transit_leg.cabin_or_class}, "
        f"{best.transit_leg.availability.raw_label}) · "
        f"[bold]₹{best.total_cost_inr:,.0f}[/] door-to-door · "
        f"[bold]{format_duration(best.total_duration_minutes)}[/] total "
        f"[dim](lower score = better)[/]"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
