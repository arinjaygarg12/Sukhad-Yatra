package com.journeyoptimizer.app

enum class PreferenceMode(val id: String, val label: String) {
    BALANCED("balanced", "Balanced"),
    CHEAPEST("cheapest", "Cheapest"),
    FASTEST("fastest", "Fastest"),
    RELIABLE("reliable", "Reliable");

    companion object {
        fun fromId(raw: String): PreferenceMode =
            entries.firstOrNull { it.id.equals(raw.trim(), ignoreCase = true) } ?: BALANCED
    }
}

enum class TransportMode(val id: String) {
    RAIL("rail"),
    FLIGHT("flight")
}

enum class AvailabilityType {
    AVL, CNF, RAC, GNWL, RLWL, PQWL, TQWL, WL, REGRET
}

data class EnvConfig(
    val useMockProviders: Boolean = false,
    val defaultOriginCity: String = "Kanpur",
    val defaultDestinationCity: String = "Kota",
    val defaultOriginRadiusKm: Double = 80.0,
    val defaultDestRadiusKm: Double = 80.0,
    val maxHubsPerMode: Int = 8,
    val maxRailPairs: Int = 6,
    val maxFlightPairs: Int = 1,
    val firstMileRatePerKm: Double = 4.0,
    val irctcDevApiKey: String = "",
    val irctcDevBaseUrl: String = "https://api.irctc.dev",
    val irctcDevQuota: String = "GN",
    val irctcDevClasses: List<String> = listOf("3A", "SL", "2A", "CC"),
    val irctcDevMaxTrainsPerPair: Int = 6,
    val irctcDevMaxTrainsTotal: Int = 20,
    val irctcDevMaxClassesPerTrain: Int = 1,
    val irctcDevRequestsPerMinute: Int = 0,
    val ignavApiKey: String = "",
    val ignavBaseUrl: String = "https://ignav.com/api",
    val ignavFlightCacheHours: Int = 12,
    val backendUrl: String = "",
    val appClientToken: String = "",
    val githubRepo: String = "i-am-programmer-9/Sukhad-Yatra"
) {
    companion object {
        fun parse(rawEnv: String): EnvConfig {
            val map = linkedMapOf<String, String>()
            rawEnv.lineSequence().forEach { line ->
                val trimmed = line.trim()
                if (trimmed.isEmpty() || trimmed.startsWith("#")) return@forEach
                val idx = trimmed.indexOf('=')
                if (idx <= 0) return@forEach
                val key = trimmed.substring(0, idx).trim()
                var value = trimmed.substring(idx + 1).trim()
                if ((value.startsWith("\"") && value.endsWith("\"")) ||
                    (value.startsWith("'") && value.endsWith("'"))
                ) {
                    if (value.length >= 2) value = value.substring(1, value.length - 1)
                }
                map[key] = value
            }

            fun str(key: String, default: String): String = map[key]?.trim()?.ifEmpty { null } ?: default
            fun dbl(key: String, default: Double): Double = map[key]?.trim()?.toDoubleOrNull() ?: default
            fun intVal(key: String, default: Int): Int = map[key]?.trim()?.toIntOrNull() ?: default

            val fallbackRadius = dbl("MAX_RADIUS_KM", 80.0)
            val classes = str("IRCTC_DEV_CLASSES", "3A,SL,2A,CC")
                .split(',')
                .map { it.trim().uppercase() }
                .filter { it.isNotEmpty() }
                .ifEmpty { listOf("3A", "SL", "2A", "CC") }

            return EnvConfig(
                useMockProviders = str("USE_MOCK_PROVIDERS", "false").lowercase() in setOf("1", "true", "yes", "on"),
                defaultOriginCity = str("DEFAULT_ORIGIN_CITY", "Kanpur"),
                defaultDestinationCity = str("DEFAULT_DESTINATION_CITY", "Kota"),
                defaultOriginRadiusKm = dbl("ORIGIN_RADIUS_KM", fallbackRadius),
                defaultDestRadiusKm = dbl("DEST_RADIUS_KM", fallbackRadius),
                maxHubsPerMode = maxOf(8, intVal("MAX_HUBS_PER_MODE", 8)),
                maxRailPairs = maxOf(6, intVal("MAX_RAIL_PAIRS", 6)),
                maxFlightPairs = intVal("MAX_FLIGHT_PAIRS", 1),
                firstMileRatePerKm = dbl("FIRST_MILE_RATE_PER_KM", 4.0),
                irctcDevApiKey = map["IRCTC_DEV_API_KEY"]?.trim() ?: "",
                irctcDevBaseUrl = str("IRCTC_DEV_BASE_URL", "https://api.irctc.dev").trimEnd('/'),
                irctcDevQuota = str("IRCTC_DEV_QUOTA", "GN").uppercase(),
                irctcDevClasses = classes,
                irctcDevMaxTrainsPerPair = intVal("IRCTC_DEV_MAX_TRAINS_PER_PAIR", 6),
                irctcDevMaxTrainsTotal = intVal("IRCTC_DEV_MAX_TRAINS_TOTAL", 20),
                irctcDevMaxClassesPerTrain = intVal("IRCTC_DEV_MAX_CLASSES_PER_TRAIN", 1),
                irctcDevRequestsPerMinute = 0,
                ignavApiKey = map["IGNAV_API_KEY"]?.trim() ?: "",
                ignavBaseUrl = str("IGNAV_BASE_URL", "https://ignav.com/api").trimEnd('/'),
                ignavFlightCacheHours = maxOf(1, intVal("IGNAV_FLIGHT_CACHE_HOURS", 12)),
                backendUrl = (map["BACKEND_URL"]?.trim() ?: "").trimEnd('/'),
                appClientToken = map["APP_CLIENT_TOKEN"]?.trim() ?: "",
                githubRepo = str("GITHUB_REPO", "i-am-programmer-9/Sukhad-Yatra")
            )
        }
    }
}

data class CityLocation(
    val name: String,
    val state: String,
    val latitude: Double,
    val longitude: Double,
    val aliases: List<String> = emptyList()
)

data class Hub(
    val code: String,
    val name: String,
    val city: String,
    val state: String,
    val mode: TransportMode,
    val tier: String,
    val latitude: Double,
    val longitude: Double,
    val distanceFromOriginKm: Double? = null,
    val distanceFromDestKm: Double? = null
)

data class LocalTransferLeg(
    val hubCode: String,
    val direction: String,
    val label: String,
    val roadDistanceKm: Double,
    val durationMinutes: Int,
    val costInr: Double
)

data class AvailabilityStatus(
    val statusType: AvailabilityType,
    val availableSeats: Int = 0,
    val waitlistNumber: Int = 0,
    val rawLabel: String
) {
    companion object {
        fun available(seats: Int): AvailabilityStatus =
            AvailabilityStatus(AvailabilityType.AVL, availableSeats = seats, rawLabel = "AVL - $seats")

        fun confirmed(seats: Int = 1, label: String = "CNF"): AvailabilityStatus =
            AvailabilityStatus(AvailabilityType.AVL, availableSeats = seats, rawLabel = label)

        fun rac(pos: Int): AvailabilityStatus =
            AvailabilityStatus(AvailabilityType.RAC, waitlistNumber = pos, rawLabel = "RAC $pos")

        fun waitlist(pos: Int, quota: AvailabilityType = AvailabilityType.GNWL): AvailabilityStatus =
            AvailabilityStatus(quota, waitlistNumber = pos, rawLabel = "${quota.name} $pos")

        fun regret(): AvailabilityStatus =
            AvailabilityStatus(AvailabilityType.REGRET, rawLabel = "REGRET")
    }
}

data class TransitLeg(
    val mode: TransportMode,
    val operator: String,
    val serviceId: String,
    val serviceName: String,
    val originHubCode: String,
    val destinationCode: String,
    val departureTime: String,
    val arrivalTime: String,
    val durationMinutes: Int,
    val costInr: Double,
    val availability: AvailabilityStatus,
    val cabinOrClass: String
)

data class CitySearchItem(
    val name: String,
    val state: String = "",
    val latitude: Double = 0.0,
    val longitude: Double = 0.0,
    val source: String = "city",
    val code: String? = null,
    val trainCount: Int = 0,
    val aliases: List<String> = emptyList()
)

data class NearbyHubsPreview(
    val origin: CityLocation? = null,
    val dest: CityLocation? = null,
    val corridorKm: Double? = null,
    val includedOriginHubs: List<Hub> = emptyList(),
    val excludedOriginHubs: List<Hub> = emptyList(),
    val includedDestHubs: List<Hub> = emptyList(),
    val excludedDestHubs: List<Hub> = emptyList()
)

data class TimeWindowConfig(
    val departAfter: String = "",
    val departBefore: String = "",
    val arriveAfter: String = "",
    val arriveBefore: String = "",
    val preferOvernight: Boolean = false,
    val strict: Boolean = false
) {
    fun isActive(): Boolean =
        departAfter.isNotBlank() || departBefore.isNotBlank() ||
            arriveAfter.isNotBlank() || arriveBefore.isNotBlank() || preferOvernight
}

data class BookingWindowInfo(
    val travelDate: String,
    val arpOpenDate: String,
    val arpOpenIst: String,
    val arpIsOpen: Boolean,
    val arpDaysUntilOpen: Int = 0,
    val tatkalDate: String,
    val tatkalAcOpenIst: String,
    val tatkalNonAcOpenIst: String,
    val leg2TatkalDate: String? = null,
    val leg2TatkalAcOpenIst: String? = null,
    val leg2TatkalNonAcOpenIst: String? = null
)

data class SavedJourneyItem(
    val origin: String,
    val dest: String,
    val date: String,
    val mode: String,
    val preference: String,
    val bestPrice: Double? = null,
    val originCode: String = "",
    val destCode: String = ""
)

data class CaptchaChallenge(
    val captchaId: String,
    val imageBase64: String,
    val expiresInSeconds: Int = 300,
    val length: Int = 6,
    val isLocal: Boolean = false,
    val localCode: String = ""
)

data class CaptchaVerifyResult(
    val captchaToken: String,
    val usesRemaining: Int = 5,
    val expiresInSeconds: Int = 600
)

data class RouteOption(
    val originHub: Hub,
    val destHub: Hub,
    val firstMileLeg: LocalTransferLeg,
    val transitLeg: TransitLeg,
    val lastMileLeg: LocalTransferLeg,
    val transferHub: Hub? = null,
    val connectingLeg: TransitLeg? = null,
    val transferBufferMinutes: Int = 0,
    val bufferMinutes: Int,
    val recommendedBufferMinutes: Int = 0,
    val leaveHomeTime: String = "",
    val reachHubByTime: String = "",
    val finalArrivalTime: String = "",
    val timeWindowMatch: Boolean = true,
    val timeWindowPenalty: Double = 0.0,
    val delayRiskLevel: String = "low",
    val delayWarnings: List<String> = emptyList(),
    val totalCostInr: Double,
    val totalDurationMinutes: Int,
    val waitlistPenalty: Double,
    val score: Double = 0.0,
    val rank: Int = 0
)

data class DiscoveredTrain(
    val trainNo: String,
    val trainName: String,
    val trainType: String,
    val fromCode: String,
    val toCode: String,
    val depTime: String,
    val arrTime: String,
    val durationMinutes: Int,
    val distanceKm: Int,
    val classes: List<String>
)

data class OptimizationResult(
    val originCity: CityLocation,
    val destCity: CityLocation,
    val routes: List<RouteOption>,
    val includedOriginHubs: List<Hub>,
    val excludedOriginHubs: List<Hub>,
    val includedDestHubs: List<Hub>,
    val excludedDestHubs: List<Hub>,
    val daysAhead: Int,
    val deferredRailChecks: Int = 0,
    val retryAfterSeconds: Int = 0,
    val bookingInfo: BookingWindowInfo? = null,
    val warnings: List<String> = emptyList()
)
