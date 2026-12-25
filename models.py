"""Shared domain models for the pan-India multi-modal travel optimizer."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

TransportMode = Literal["rail", "flight"]
PreferenceMode = Literal["balanced", "cheapest", "fastest", "reliable"]
AvailabilityType = Literal["AVL", "CNF", "RAC", "GNWL", "RLWL", "PQWL", "TQWL", "WL", "REGRET"]


class CityLocation(BaseModel):
    """Represents a city origin or destination with coordinates."""

    name: str
    state: str = ""
    latitude: float
    longitude: float
    aliases: list[str] = Field(default_factory=list)


class CitySearchResult(BaseModel):
    """Ranked autocomplete entry across curated cities, railways.db stations, and OSM geocoding."""

    name: str
    state: str = ""
    latitude: float
    longitude: float
    source: Literal["city", "station", "osm"] = "city"
    code: str | None = None
    train_count: int = 0
    aliases: list[str] = Field(default_factory=list)


class Hub(BaseModel):
    """Represents a railway junction or airport hub anywhere in India."""

    code: str
    name: str
    city: str
    state: str = ""
    mode: TransportMode
    tier: str = "major"
    latitude: float
    longitude: float
    distance_from_origin_km: float | None = None
    distance_from_destination_km: float | None = None


class LocalTransferLeg(BaseModel):
    """Estimated first-mile or last-mile local connector (bus + auto at Rs 4/km)."""

    hub_code: str
    direction: Literal["first_mile", "last_mile"] = "first_mile"
    label: str = "Bus + Auto (std. ₹4/km)"
    road_distance_km: float = Field(ge=0.0)
    duration_minutes: int = Field(ge=0)
    cost_inr: float = Field(ge=0.0)
    rate_per_km: float = Field(ge=0.0)


FirstMileLeg = LocalTransferLeg


class AvailabilityStatus(BaseModel):
    """Seat/ticket availability status for a rail or flight leg."""

    status_type: AvailabilityType
    available_seats: int = Field(default=0, ge=0)
    waitlist_number: int = Field(default=0, ge=0)
    raw_label: str

    @classmethod
    def available(cls, seats: int) -> "AvailabilityStatus":
        """Create an available seat status formatted as 'AVL - <seats>'."""
        return cls(
            status_type="AVL",
            available_seats=seats,
            waitlist_number=0,
            raw_label=f"AVL - {seats}",
        )

    @classmethod
    def confirmed(cls, seats: int = 12, label: str | None = None) -> "AvailabilityStatus":
        """Create an available/confirmed status (defaults to 'AVL - <seats>')."""
        return cls(
            status_type="AVL",
            available_seats=seats,
            waitlist_number=0,
            raw_label=label or f"AVL - {seats}",
        )

    @classmethod
    def rac(cls, position: int) -> "AvailabilityStatus":
        """Create an RAC availability status."""
        return cls(status_type="RAC", waitlist_number=position, raw_label=f"RAC {position}")

    @classmethod
    def waitlist(
        cls,
        position: int,
        wl_type: Literal["GNWL", "RLWL", "PQWL", "TQWL", "WL"] = "GNWL",
    ) -> "AvailabilityStatus":
        """Create a quota-specific waitlisted availability status."""
        return cls(
            status_type=wl_type,
            waitlist_number=position,
            raw_label=f"{wl_type} {position}",
        )

    @classmethod
    def regret(cls) -> "AvailabilityStatus":
        """Create a REGRET status when Indian Railways WL cap is exhausted."""
        return cls(status_type="REGRET", waitlist_number=0, raw_label="REGRET")


class TransitLeg(BaseModel):
    """Represents a main rail or flight leg from an origin hub to a destination hub."""

    mode: TransportMode
    operator: str
    service_id: str
    service_name: str
    origin_hub_code: str
    destination_code: str
    departure_time: str
    arrival_time: str
    duration_minutes: int = Field(gt=0)
    cost_inr: float = Field(ge=0.0)
    availability: AvailabilityStatus
    cabin_or_class: str


class BookingWindowInfo(BaseModel):
    """Advance booking (ARP) and Tatkal opening schedule in IST."""

    travel_date: str
    arp_open_date: str
    arp_open_ist: str
    arp_is_open: bool
    arp_days_until_open: int = 0
    tatkal_date: str
    tatkal_ac_open_ist: str
    tatkal_non_ac_open_ist: str
    leg2_tatkal_date: str | None = None
    leg2_tatkal_ac_open_ist: str | None = None
    leg2_tatkal_non_ac_open_ist: str | None = None


class RouteOption(BaseModel):
    """Scored 3-leg (or 2-part broken rail) door-to-door route."""

    origin_hub: Hub
    dest_hub: Hub
    first_mile_leg: LocalTransferLeg
    transit_leg: TransitLeg
    last_mile_leg: LocalTransferLeg
    transfer_hub: Hub | None = None
    connecting_leg: TransitLeg | None = None
    transfer_buffer_minutes: int = Field(default=0, ge=0)
    buffer_minutes: int = Field(ge=0)
    recommended_buffer_minutes: int = Field(default=0, ge=0)
    leave_home_time: str = ""
    reach_hub_by_time: str = ""
    final_arrival_time: str = ""
    time_window_match: bool = True
    time_window_penalty: float = Field(default=0.0, ge=0.0)
    delay_risk_level: Literal["low", "moderate", "high"] = "low"
    delay_warnings: list[str] = Field(default_factory=list)
    total_cost_inr: float = Field(ge=0.0)
    total_duration_minutes: int = Field(gt=0)
    waitlist_penalty: float = Field(ge=0.0)
    score: float = Field(ge=0.0)
    rank: int = Field(default=0, ge=0)


class OptimizationResult(BaseModel):
    """Output bundle containing ranked 3-leg routes, hub filtering info, and notices."""

    origin_city: CityLocation
    destination_city: CityLocation
    routes: list[RouteOption]
    included_origin_hubs: list[Hub]
    excluded_origin_hubs: list[Hub]
    included_dest_hubs: list[Hub]
    excluded_dest_hubs: list[Hub]
    days_ahead: int = 0
    deferred_rail_checks: int = 0
    retry_after_seconds: int = 0
    booking_info: BookingWindowInfo | None = None
    warnings: list[str] = Field(default_factory=list)
