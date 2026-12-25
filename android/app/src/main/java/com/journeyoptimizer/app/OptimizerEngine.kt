package com.journeyoptimizer.app

import java.time.LocalDate
import java.time.LocalDateTime
import java.time.LocalTime
import java.time.temporal.ChronoUnit
import kotlin.math.max
import kotlin.math.min
import kotlin.math.pow
import kotlin.math.roundToInt

object OptimizerEngine {
    const val TRAIN_BOOKING_WINDOW_DAYS = 60
    const val FLIGHT_BOOKING_WINDOW_DAYS = 180
    const val DEFAULT_MAX_TRAINS_TOTAL = 20
    const val MIN_CONNECTING_BUFFER_MINUTES = 90
    const val MAX_CONNECTING_WAIT_MINUTES = 720
    const val MIN_RAIL_RESULTS = 6

    private val TIER_PRIORITY = mapOf("major" to 0, "airport" to 0, "junction" to 1, "regional" to 2)
    private val WL_QUOTA_MULTIPLIERS = mapOf(
        "GNWL" to 1.00,
        "WL" to 1.00,
        "RLWL" to 1.35,
        "PQWL" to 1.60,
        "TQWL" to 1.85
    )

    val PREFERENCE_CLASS_ORDER: Map<PreferenceMode, List<String>> = mapOf(
        PreferenceMode.BALANCED to listOf("3A", "SL", "2A", "CC", "3E"),
        PreferenceMode.CHEAPEST to listOf("SL", "2S", "3E", "3A", "CC"),
        PreferenceMode.FASTEST to listOf("CC", "EC", "3A", "2A", "1A"),
        PreferenceMode.RELIABLE to listOf("3A", "2A", "1A", "CC", "SL")
    )

    fun parseClassChoice(choice: String): Triple<List<String>?, Int?, Boolean> {
        return when (val v = choice.trim()) {
            "Auto (1/train)", "Auto (Best 1)" -> Triple(null, 1, false)
            "SL+3AC" -> Triple(listOf("3A", "SL"), 2, false)
            "Top 2 (Pref)" -> Triple(null, 2, false)
            "SL+3AC+2AC" -> Triple(listOf("3A", "SL", "2A"), 3, false)
            "Top 3 (Pref)" -> Triple(null, 3, false)
            "" -> Triple(null, null, false)
            else -> Triple(listOf(v.uppercase()), 1, true)
        }
    }

    fun isViableAvailability(avail: AvailabilityStatus): Boolean {
        val status = avail.statusType
        if (status == AvailabilityType.REGRET) return false
        val wl = avail.waitlistNumber
        return when (status) {
            AvailabilityType.GNWL, AvailabilityType.WL -> wl <= 40
            AvailabilityType.RLWL -> wl < 20
            AvailabilityType.PQWL -> wl < 15
            AvailabilityType.TQWL -> wl < 10
            else -> true
        }
    }

    fun calculateWaitlistPenalty(avail: AvailabilityStatus): Double {
        return when (avail.statusType) {
            AvailabilityType.AVL, AvailabilityType.CNF -> 0.0
            AvailabilityType.RAC -> min(0.35, 0.10 + 0.01 * avail.waitlistNumber)
            AvailabilityType.REGRET -> 4.0
            else -> {
                val wl = avail.waitlistNumber.toDouble()
                val base = 0.25 + 0.018 * wl + 0.00018 * wl.pow(2.0)
                val mult = WL_QUOTA_MULTIPLIERS[avail.statusType.name] ?: 1.0
                min(3.25, ((base * mult) * 10_000.0).roundToInt() / 10_000.0)
            }
        }
    }

    private fun filterHubsWithinRadius(
        coords: Pair<Double, Double>,
        hubs: List<Hub>,
        maxRadiusKm: Double,
        isOrigin: Boolean
    ): Pair<List<Hub>, List<Hub>> {
        val included = mutableListOf<Hub>()
        val excluded = mutableListOf<Hub>()
        for (h in hubs) {
            val d = (GeoUtils.haversineKm(coords, Pair(h.latitude, h.longitude)) * 10.0).roundToInt() / 10.0
            val annotated = if (isOrigin) h.copy(distanceFromOriginKm = d) else h.copy(distanceFromDestKm = d)
            if (d <= maxRadiusKm) included.add(annotated) else excluded.add(annotated)
        }
        if (isOrigin) {
            included.sortBy { it.distanceFromOriginKm ?: 0.0 }
            excluded.sortBy { it.distanceFromOriginKm ?: 0.0 }
        } else {
            included.sortBy { it.distanceFromDestKm ?: 0.0 }
            excluded.sortBy { it.distanceFromDestKm ?: 0.0 }
        }
        return Pair(included, excluded)
    }

    private fun capHubsPerMode(hubs: List<Hub>, isOrigin: Boolean, limit: Int): List<Hub> {
        val out = mutableListOf<Hub>()
        for (mode in TransportMode.entries) {
            val group = hubs.filter { it.mode == mode }.toMutableList()
            if (group.size <= limit) {
                out.addAll(group)
                continue
            }
            group.sortWith(compareBy({ h ->
                val dist = (if (isOrigin) h.distanceFromOriginKm else h.distanceFromDestKm) ?: 0.0
                val tierPen = if (dist <= 8.0) {
                    (TIER_PRIORITY[h.tier] ?: 2) * 8.0
                } else {
                    if (h.tier == "regional") 35.0 else (TIER_PRIORITY[h.tier] ?: 2) * 10.0
                }
                dist + tierPen
            }, { h -> (if (isOrigin) h.distanceFromOriginKm else h.distanceFromDestKm) ?: 0.0 }))
            val capped = group.take(limit).sortedBy { (if (isOrigin) it.distanceFromOriginKm else it.distanceFromDestKm) ?: 0.0 }
            out.addAll(capped)
        }
        return out
    }

    private fun selectCandidatePairs(
        originCoords: Pair<Double, Double>,
        destCoords: Pair<Double, Double>,
        originHubs: List<Hub>,
        destHubs: List<Hub>,
        corridorCounts: Map<String, Int>,
        maxHubsPerMode: Int,
        preference: PreferenceMode,
        maxRailPairs: Int,
        preferredOriginCode: String? = null,
        preferredDestCode: String? = null
    ): List<Pair<Hub, Hub>> {
        var cappedOrig = capHubsPerMode(originHubs, isOrigin = true, limit = maxHubsPerMode)
            .filter { it.mode == TransportMode.RAIL }
        var cappedDest = capHubsPerMode(destHubs, isOrigin = false, limit = maxHubsPerMode)
            .filter { it.mode == TransportMode.RAIL }
        if (!preferredOriginCode.isNullOrBlank() && cappedOrig.none { it.code == preferredOriginCode }) {
            originHubs.firstOrNull { it.code == preferredOriginCode }?.let { cappedOrig = listOf(it) + cappedOrig }
        }
        if (!preferredDestCode.isNullOrBlank() && cappedDest.none { it.code == preferredDestCode }) {
            destHubs.firstOrNull { it.code == preferredDestCode }?.let { cappedDest = listOf(it) + cappedDest }
        }
        val directKm = GeoUtils.haversineKm(originCoords, destCoords)

        val anyCatalogHit = corridorCounts.isNotEmpty() && cappedOrig.any { o ->
            cappedDest.any { d -> corridorCounts.containsKey("${o.code}:${d.code}") }
        }

        val scored = mutableListOf<Triple<Double, Hub, Hub>>()
        for (oHub in cappedOrig) {
            val oDist = oHub.distanceFromOriginKm ?: 0.0
            for (dHub in cappedDest) {
                if (oHub.code == dHub.code) continue
                val interKm = GeoUtils.haversineKm(Pair(oHub.latitude, oHub.longitude), Pair(dHub.latitude, dHub.longitude))
                if (interKm < 25.0) continue
                val dDist = dHub.distanceFromDestKm ?: 0.0
                if (directKm > 120.0 && (oDist + interKm + dDist) > (directKm * 1.45 + 60.0)) continue

                val dPenalty = if (dDist <= 15.0) dDist else dDist * 1.8
                val localWeight = if (preference == PreferenceMode.FASTEST) 1.45 else 1.0
                val detourKm = maxOf(0.0, (oDist + interKm + dDist) - directKm)
                val oTier = if (oDist <= 8.0) (TIER_PRIORITY[oHub.tier] ?: 2) * 8.0 else if (oHub.tier == "regional") 35.0 else (TIER_PRIORITY[oHub.tier] ?: 2) * 10.0
                val dTier = if (dDist <= 8.0) (TIER_PRIORITY[dHub.tier] ?: 2) * 8.0 else if (dHub.tier == "regional") 35.0 else (TIER_PRIORITY[dHub.tier] ?: 2) * 10.0
                var score = (oDist + dPenalty) * localWeight + detourKm * 1.2 + oTier + dTier
                if (!preferredOriginCode.isNullOrBlank() && oHub.code == preferredOriginCode) score -= 35.0
                if (!preferredDestCode.isNullOrBlank() && dHub.code == preferredDestCode) score -= 35.0
                if (anyCatalogHit) {
                    val cnt = corridorCounts["${oHub.code}:${dHub.code}"] ?: 0
                    score += if (cnt > 0) -min(24.0, cnt * 2.0) else 60.0
                }
                scored.add(Triple(score, oHub, dHub))
            }
        }

        val effectiveLimit = if (preference == PreferenceMode.FASTEST) min(maxRailPairs, 2) else maxRailPairs
        scored.sortBy { it.first }
        val chosen = mutableListOf<Pair<Hub, Hub>>()
        val overflow = mutableListOf<Pair<Hub, Hub>>()
        val seenOriginKeys = mutableSetOf<String>()
        val nonMajorDestUsed = mutableSetOf<String>()

        for ((_, oHub, dHub) in scored) {
            val oDist = oHub.distanceFromOriginKm ?: 999.0
            val oKey = if (oDist <= 15.0) "station:${oHub.code}" else "city:${oHub.city.lowercase()}"
            val dDist = dHub.distanceFromDestKm ?: 999.0
            val nonMajorRepeat = dHub.tier != "major" && dDist > 15.0 && dHub.code in nonMajorDestUsed
            if (oKey !in seenOriginKeys && !nonMajorRepeat) {
                seenOriginKeys.add(oKey)
                if (dHub.tier != "major") nonMajorDestUsed.add(dHub.code)
                chosen.add(Pair(oHub, dHub))
                if (chosen.size >= effectiveLimit) return chosen
            } else {
                overflow.add(Pair(oHub, dHub))
            }
        }
        for (p in overflow) {
            if (chosen.size >= effectiveLimit) break
            chosen.add(p)
        }
        return chosen
    }

    private fun mockTrainsForPair(
        oHub: Hub,
        dHub: Hub,
        travelDate: LocalDate,
        today: LocalDate
    ): List<TransitLeg> {
        val daysAhead = ChronoUnit.DAYS.between(today, travelDate).toInt().coerceAtLeast(0)
        val distKm = (GeoUtils.haversineKm(Pair(oHub.latitude, oHub.longitude), Pair(dHub.latitude, dHub.longitude)) * 1.18).roundToInt().coerceAtLeast(90)
        val seed = (oHub.code + dHub.code).hashCode().let { if (it < 0) -it else it } % 4000
        val sfMin = maxOf(140, (distKm / 66.0 * 60.0).roundToInt())
        val expMin = maxOf(170, (distKm / 55.0 * 60.0).roundToInt())
        val depMin = (seed % 720) + 360

        fun hhmm(m: Int): String = "%02d:%02d".format((m / 60) % 24, m % 60)
        fun dateStatus(shortStatus: AvailabilityStatus, mid: AvailabilityStatus, adv: AvailabilityStatus): AvailabilityStatus =
            when {
                daysAhead <= 7 -> shortStatus
                daysAhead <= 25 -> mid
                else -> adv
            }

        return listOf(
            TransitLeg(
                mode = TransportMode.RAIL,
                operator = "Indian Railways",
                serviceId = "${12000 + seed}",
                serviceName = "${oHub.city}–${dHub.city} SF Exp",
                originHubCode = oHub.code,
                destinationCode = dHub.code,
                departureTime = hhmm(depMin),
                arrivalTime = hhmm(depMin + sfMin),
                durationMinutes = sfMin,
                costInr = GeoUtils.estimateIrctcFare("3A", distKm, "SF"),
                availability = dateStatus(
                    AvailabilityStatus.waitlist(8, AvailabilityType.GNWL),
                    AvailabilityStatus.available(24),
                    AvailabilityStatus.available(68)
                ),
                cabinOrClass = "3A"
            ),
            TransitLeg(
                mode = TransportMode.RAIL,
                operator = "Indian Railways",
                serviceId = "${15000 + seed}",
                serviceName = "${oHub.city}–${dHub.city} Express",
                originHubCode = oHub.code,
                destinationCode = dHub.code,
                departureTime = hhmm(depMin + 150),
                arrivalTime = hhmm(depMin + 150 + expMin),
                durationMinutes = expMin,
                costInr = GeoUtils.estimateIrctcFare("SL", distKm, "Exp"),
                availability = dateStatus(
                    AvailabilityStatus.waitlist(26, AvailabilityType.GNWL),
                    AvailabilityStatus.waitlist(12, AvailabilityType.GNWL),
                    AvailabilityStatus.available(54)
                ),
                cabinOrClass = "SL"
            ),
            TransitLeg(
                mode = TransportMode.RAIL,
                operator = "Indian Railways",
                serviceId = "${12000 + seed}",
                serviceName = "${oHub.city}–${dHub.city} SF Exp",
                originHubCode = oHub.code,
                destinationCode = dHub.code,
                departureTime = hhmm(depMin),
                arrivalTime = hhmm(depMin + sfMin),
                durationMinutes = sfMin,
                costInr = GeoUtils.estimateIrctcFare("2A", distKm, "SF"),
                availability = AvailabilityStatus.available(14),
                cabinOrClass = "2A"
            )
        )
    }

    private fun parseHhmmMinutes(hhmm: String): Int {
        val parts = hhmm.trim().split(":", limit = 2)
        val hour = (parts.getOrNull(0)?.toIntOrNull() ?: 0) % 24
        val min = (parts.getOrNull(1)?.take(2)?.toIntOrNull() ?: 0) % 60
        return hour * 60 + min
    }

    private fun leg1ArrivalDateTime(queryDate: LocalDate, depHhmm: String, durationMinutes: Int): LocalDateTime {
        val depMin = parseHhmmMinutes(depHhmm)
        return LocalDateTime.of(queryDate, LocalTime.MIDNIGHT).plusMinutes((depMin + max(1, durationMinutes)).toLong())
    }

    private fun connectionWaitMinutes(arr1Dt: LocalDateTime, leg2Date: LocalDate, dep2Hhmm: String): Int {
        val dep2Dt = LocalDateTime.of(leg2Date, LocalTime.MIDNIGHT).plusMinutes(parseHhmmMinutes(dep2Hhmm).toLong())
        return ChronoUnit.MINUTES.between(arr1Dt, dep2Dt).toInt()
    }

    private fun selectConnectingMajorHubs(
        originCoords: Pair<Double, Double>,
        destCoords: Pair<Double, Double>,
        originHubs: List<Hub>,
        destHubs: List<Hub>,
        catalog: AssetCatalog,
        originCityName: String,
        destCityName: String,
        maxHubs: Int = 3
    ): List<Hub> {
        val origRail = originHubs.filter { it.mode == TransportMode.RAIL }
        val destRail = destHubs.filter { it.mode == TransportMode.RAIL }
        if (origRail.isEmpty() || destRail.isEmpty()) return emptyList()

        val directKm = max(GeoUtils.haversineKm(originCoords, destCoords), 1.0)
        val excluded = setOf(originCityName.trim().lowercase(), destCityName.trim().lowercase())
        val origCodes = origRail.map { it.code }
        val destCodes = destRail.map { it.code }
        val counts = catalog.corridorCounts

        val scored = mutableListOf<Pair<Pair<Int, Double>, Hub>>()
        for (hub in catalog.hubs) {
            if (hub.mode != TransportMode.RAIL || hub.tier != "major") continue
            if (hub.city.trim().lowercase() in excluded) continue
            val d1 = GeoUtils.haversineKm(originCoords, Pair(hub.latitude, hub.longitude))
            val d2 = GeoUtils.haversineKm(Pair(hub.latitude, hub.longitude), destCoords)
            if (d1 < 25.0 || d2 < 25.0) continue
            if ((d1 + d2) > directKm * 1.45 + 60.0) continue

            val leg1Count = origCodes.sumOf { o -> counts["$o:${hub.code}"] ?: 0 }
            val leg2Count = destCodes.sumOf { d -> counts["${hub.code}:$d"] ?: 0 }
            if (counts.isNotEmpty() && (leg1Count == 0 || leg2Count == 0)) continue

            val detourKm = max(0.0, (d1 + d2) - directKm)
            val hasBoth = if (leg1Count > 0 && leg2Count > 0) 0 else 1
            val rankVal = d1 * 1.15 + detourKm * 1.5 - min(20, leg2Count) * 5.0
            scored.add(Pair(Pair(hasBoth, rankVal), hub))
        }
        scored.sortWith(compareBy({ it.first.first }, { it.first.second }))
        val chosen = mutableListOf<Hub>()
        val seenCityCount = HashMap<String, Int>()
        for ((_, hub) in scored) {
            val ck = hub.city.trim().lowercase()
            if ((seenCityCount[ck] ?: 0) >= 2) continue
            chosen.add(hub)
            seenCityCount[ck] = (seenCityCount[ck] ?: 0) + 1
            if (chosen.size >= maxHubs) break
        }
        return chosen
    }

    private fun formatMinutesHhmm(totalMinutes: Int): String {
        val wrapped = ((totalMinutes % 1440) + 1440) % 1440
        return "%02d:%02d".format(wrapped / 60, wrapped % 60)
    }

    fun parseOptionalHhmm(raw: String?): Int? {
        val text = raw?.trim().orEmpty()
        if (text.isEmpty()) return null
        val parts = text.split(":", limit = 2)
        if (parts.size != 2) return null
        val h = parts[0].toIntOrNull() ?: return null
        val m = parts[1].take(2).toIntOrNull() ?: return null
        if (h !in 0..23 || m !in 0..59) return null
        return h * 60 + m
    }

    private fun circularMinuteDistance(v: Int, target: Int): Int {
        val diff = kotlin.math.abs(((v % 1440) + 1440) % 1440 - ((target % 1440) + 1440) % 1440)
        return min(diff, 1440 - diff)
    }

    fun minutesOutsideWindow(valueMin: Int, startMin: Int?, endMin: Int?): Int {
        if (startMin == null && endMin == null) return 0
        val v = ((valueMin % 1440) + 1440) % 1440
        if (startMin != null && endMin != null) {
            val s = ((startMin % 1440) + 1440) % 1440
            val e = ((endMin % 1440) + 1440) % 1440
            if (s <= e) {
                if (v in s..e) return 0
            } else {
                if (v >= s || v <= e) return 0
            }
            return min(circularMinuteDistance(v, s), circularMinuteDistance(v, e))
        }
        if (startMin != null) {
            val s = ((startMin % 1440) + 1440) % 1440
            return if (v >= s) 0 else min(s - v, 1440 - (s - v))
        }
        val e = ((endMin!! % 1440) + 1440) % 1440
        return if (v <= e) 0 else min(v - e, 1440 - (v - e))
    }

    private fun isFogSeason(travelDate: LocalDate, oHub: Hub, dHub: Hub, midHub: Hub?): Boolean {
        val m = travelDate.monthValue
        val d = travelDate.dayOfMonth
        if (!(m == 12 || m == 1 || (m == 2 && d <= 15))) return false
        return oHub.latitude >= 24.5 || dHub.latitude >= 24.5 || (midHub != null && midHub.latitude >= 24.5)
    }

    fun computeBookingReminders(
        travelDate: LocalDate,
        referenceDate: LocalDate = LocalDate.now(),
        hasNextDayLeg2: Boolean = false
    ): BookingWindowInfo {
        val arpDate = travelDate.minusDays(TRAIN_BOOKING_WINDOW_DAYS.toLong())
        val daysUntil = max(0, ChronoUnit.DAYS.between(referenceDate, arpDate).toInt())
        val tatkalDate = travelDate.minusDays(1)
        val leg2Date = if (hasNextDayLeg2) travelDate else null
        return BookingWindowInfo(
            travelDate = travelDate.toString(),
            arpOpenDate = arpDate.toString(),
            arpOpenIst = "$arpDate 08:00 IST",
            arpIsOpen = !referenceDate.isBefore(arpDate),
            arpDaysUntilOpen = daysUntil,
            tatkalDate = tatkalDate.toString(),
            tatkalAcOpenIst = "$tatkalDate 10:00 IST",
            tatkalNonAcOpenIst = "$tatkalDate 11:00 IST",
            leg2TatkalDate = leg2Date?.toString(),
            leg2TatkalAcOpenIst = leg2Date?.let { "$it 10:00 IST" },
            leg2TatkalNonAcOpenIst = leg2Date?.let { "$it 11:00 IST" }
        )
    }

    private fun enrichTimingAndRisk(
        option: RouteOption,
        travelDate: LocalDate
    ): RouteOption {
        val oHub = option.originHub
        val dHub = option.destHub
        val midHub = option.transferHub
        val leg1 = option.transitLeg
        val leg2 = option.connectingLeg
        val fm = option.firstMileLeg
        val lm = option.lastMileLeg

        val depMin = parseHhmmMinutes(leg1.departureTime)
        val reachHubMin = depMin - option.bufferMinutes
        val leaveHomeMin = reachHubMin - fm.durationMinutes
        val finalArrStr = leg2?.arrivalTime ?: leg1.arrivalTime
        val finalHubArrMin = parseHhmmMinutes(finalArrStr)
        val doorArrMin = finalHubArrMin + lm.durationMinutes

        val warnings = mutableListOf<String>()
        var riskScore = 0
        var recBuf = option.bufferMinutes

        if (leg1.mode == TransportMode.RAIL) {
            if (oHub.tier == "major") {
                recBuf = max(recBuf, 30)
                warnings.add("Major junction (${oHub.code}): allow ~${recBuf}m for crowd, security & platform walk.")
            } else if (oHub.tier == "regional") {
                warnings.add("Regional halt (${oHub.code}): short 1–2 min stop—reach the platform early.")
            }
            val fog = isFogSeason(travelDate, oHub, dHub, midHub)
            if (fog) {
                recBuf = max(recBuf, 35)
                riskScore += 1
                warnings.add("Winter fog season (Dec–Feb): North-India rail delays of 1–4 hrs are common; check NTES live status.")
            }
            val longestLeg = max(leg1.durationMinutes, leg2?.durationMinutes ?: 0)
            if (longestLeg >= 720) {
                riskScore += 1
                warnings.add("Long-haul rail leg (${longestLeg / 60}h+): higher chance of cumulative delay.")
            }
            if (midHub != null && leg2 != null) {
                val minSafe = if (fog) 180 else 120
                if (option.transferBufferMinutes < 120) {
                    riskScore += 2
                    warnings.add("Tight connection at ${midHub.code} (${option.transferBufferMinutes}m layover).")
                } else if (option.transferBufferMinutes < minSafe) {
                    riskScore += 1
                    warnings.add("Moderate transfer buffer at ${midHub.code} (${option.transferBufferMinutes}m).")
                }
            }
        } else if (leg1.durationMinutes >= 180) {
            warnings.add("Multi-segment/long flight: keep extra margin for boarding & baggage claim.")
        }

        val arrHour = ((finalHubArrMin % 1440) + 1440) % 1440 / 60
        if (arrHour in 0..4 && lm.roadDistanceKm >= 3.0) {
            riskScore += 1
            warnings.add("Late-night arrival ($finalArrStr): plan a cab/auto for ${lm.roadDistanceKm.toInt()} km (buses limited).")
        }
        val depHour = ((depMin % 1440) + 1440) % 1440 / 60
        if (depHour in 0..4 && fm.roadDistanceKm >= 5.0) {
            warnings.add("Early/overnight departure (${leg1.departureTime}): arrange cab/auto for ${fm.roadDistanceKm.toInt()} km first-mile.")
        }

        val riskLevel = when {
            riskScore >= 3 -> "high"
            riskScore >= 1 -> "moderate"
            else -> "low"
        }

        return option.copy(
            recommendedBufferMinutes = recBuf,
            leaveHomeTime = formatMinutesHhmm(leaveHomeMin),
            reachHubByTime = formatMinutesHhmm(reachHubMin),
            finalArrivalTime = formatMinutesHhmm(doorArrMin),
            delayRiskLevel = riskLevel,
            delayWarnings = warnings
        )
    }

    private fun scoreRoutes(
        candidates: List<RouteOption>,
        preference: PreferenceMode,
        timeWindow: TimeWindowConfig = TimeWindowConfig()
    ): List<RouteOption> {
        if (candidates.isEmpty()) return emptyList()
        val (wCost, wTime, wWl) = when (preference) {
            PreferenceMode.BALANCED -> Triple(0.35, 0.35, 0.30)
            PreferenceMode.CHEAPEST -> Triple(0.60, 0.15, 0.25)
            PreferenceMode.FASTEST -> Triple(0.15, 0.65, 0.20)
            PreferenceMode.RELIABLE -> Triple(0.25, 0.20, 0.55)
        }
        val depAfterMin = parseOptionalHhmm(timeWindow.departAfter)
        val depBeforeMin = parseOptionalHhmm(timeWindow.departBefore)
        val arrAfterMin = parseOptionalHhmm(timeWindow.arriveAfter)
        val arrBeforeMin = parseOptionalHhmm(timeWindow.arriveBefore)
        val hasWindow = depAfterMin != null || depBeforeMin != null || arrAfterMin != null || arrBeforeMin != null

        val minCost = candidates.minOf { it.totalCostInr }
        val maxCost = candidates.maxOf { it.totalCostInr }
        val minTime = candidates.minOf { it.totalDurationMinutes.toDouble() }
        val maxTime = candidates.maxOf { it.totalDurationMinutes.toDouble() }
        fun norm(v: Double, lo: Double, hi: Double) = if (hi <= lo) 0.0 else (v - lo) / (hi - lo)

        val scored = candidates.map { r ->
            val depM = parseHhmmMinutes(r.transitLeg.departureTime)
            val arrM = parseHhmmMinutes(r.connectingLeg?.arrivalTime ?: r.transitLeg.arrivalTime)
            val totalOut = minutesOutsideWindow(depM, depAfterMin, depBeforeMin) +
                minutesOutsideWindow(arrM, arrAfterMin, arrBeforeMin)
            val winMatch = totalOut == 0
            val winPenalty = if (hasWindow && totalOut > 0) min(1.2, totalOut / 180.0) else 0.0
            val overnightBonus = if (timeWindow.preferOvernight) {
                val dh = depM / 60
                val ah = arrM / 60
                when {
                    dh in 20..23 && ah in 5..10 -> -0.18
                    dh in 19..23 || ah in 5..10 -> -0.06
                    else -> 0.0
                }
            } else {
                0.0
            }
            val composite = max(
                0.0,
                wCost * norm(r.totalCostInr, minCost, maxCost) +
                    wTime * norm(r.totalDurationMinutes.toDouble(), minTime, maxTime) +
                    wWl * r.waitlistPenalty +
                    winPenalty +
                    overnightBonus
            )
            r.copy(
                score = (composite * 10_000.0).roundToInt() / 10_000.0,
                timeWindowMatch = winMatch,
                timeWindowPenalty = (winPenalty * 10_000.0).roundToInt() / 10_000.0
            )
        }.sortedWith(
            compareBy(
                { if (it.transferHub == null) 0 else 1 },
                { if (it.timeWindowMatch) 0 else 1 },
                { it.score },
                { it.totalCostInr },
                { it.totalDurationMinutes }
            )
        )

        return scored.mapIndexed { idx, r -> r.copy(rank = idx + 1) }
    }

    fun optimizeBatch(
        catalog: AssetCatalog,
        irctcClient: IrctcDevClient,
        flightClient: IgnavFlightClient,
        originCityName: String,
        destCityName: String,
        travelDate: LocalDate,
        originRadiusKm: Double,
        destRadiusKm: Double,
        preference: PreferenceMode,
        modeFilter: TransportMode? = TransportMode.RAIL,
        classChoice: String,
        maxBudgetInr: Double?,
        useMock: Boolean,
        maxRailPairs: Int,
        maxTrainsTotal: Int = DEFAULT_MAX_TRAINS_TOTAL,
        timeWindow: TimeWindowConfig = TimeWindowConfig(),
        originStationCode: String? = null,
        destStationCode: String? = null,
        preferredClassesOverride: List<String>? = null,
        strictClassesOverride: Boolean? = null
    ): OptimizationResult {
        val today = LocalDate.now()
        val daysAhead = ChronoUnit.DAYS.between(today, travelDate).toInt()
        require(daysAhead >= 0) { "Travel date $travelDate is in the past." }
        require(daysAhead <= FLIGHT_BOOKING_WINDOW_DAYS) {
            "Travel date $travelDate exceeds $FLIGHT_BOOKING_WINDOW_DAYS-day advance window."
        }

        val originLoc = catalog.resolveCity(originCityName, stationCode = originStationCode)
        val destLoc = catalog.resolveCity(destCityName, stationCode = destStationCode)
        val prefOriginCode = originStationCode?.trim()?.uppercase()?.takeIf { it.isNotEmpty() }
            ?: originLoc.aliases.singleOrNull()?.takeIf { it.length in 1..6 && it.all { ch -> ch.isUpperCase() || ch.isDigit() } }
        val prefDestCode = destStationCode?.trim()?.uppercase()?.takeIf { it.isNotEmpty() }
            ?: destLoc.aliases.singleOrNull()?.takeIf { it.length in 1..6 && it.all { ch -> ch.isUpperCase() || ch.isDigit() } }
        val origCoords = Pair(originLoc.latitude, originLoc.longitude)
        val destCoords = Pair(destLoc.latitude, destLoc.longitude)
        require(
            !(prefOriginCode != null && prefDestCode != null && prefOriginCode == prefDestCode) &&
                !(originLoc.name.equals(destLoc.name, ignoreCase = true) && GeoUtils.haversineKm(origCoords, destCoords) < 1.0)
        ) { "Origin and destination stations/cities must be different." }

        val warnings = mutableListOf<String>()
        val trainsWithinWindow = daysAhead <= TRAIN_BOOKING_WINDOW_DAYS
        if (!trainsWithinWindow) {
            warnings.add("Date is +${daysAhead}d ahead (Rail booking limit is 60d).")
        }
        val wantRail = modeFilter != TransportMode.FLIGHT
        val wantFlight = modeFilter != TransportMode.RAIL
        val railReady = useMock || irctcClient.apiReady()
        val flightReady = useMock || flightClient.apiReady()
        if (wantRail && !railReady && modeFilter == TransportMode.RAIL) {
            error("Rail mode selected, but IRCTC_DEV_API_KEY is not configured (turn on Mock mode for offline testing).")
        }
        if (wantFlight && !flightReady && modeFilter == TransportMode.FLIGHT) {
            error("Flight mode selected, but IGNAV_API_KEY is not configured (turn on Mock mode for offline testing).")
        }
        if (!railReady && !flightReady) {
            error("No API keys configured in bundled .env (turn on Mock mode for offline testing).")
        }
        if (wantFlight && !flightReady) {
            warnings.add("Live flight search skipped: IGNAV_API_KEY not configured.")
        }

        val (rawIncOrigin, rawExcOrigin) = filterHubsWithinRadius(origCoords, catalog.hubs, originRadiusKm, isOrigin = true)
        val (rawIncDest, rawExcDest) = filterHubsWithinRadius(destCoords, catalog.hubs, destRadiusKm, isOrigin = false)
        val incOrigin = rawIncOrigin.toMutableList()
        val excOrigin = rawExcOrigin.toMutableList()
        val incDest = rawIncDest.toMutableList()
        val excDest = rawExcDest.toMutableList()

        // Force-include exact user-selected railway stations (even if absent from curated hubs CSV)
        if (prefOriginCode != null && incOrigin.none { it.code == prefOriginCode }) {
            catalog.findStationHub(prefOriginCode)?.let { h ->
                val d = (GeoUtils.haversineKm(origCoords, h.latitude to h.longitude) * 10.0).roundToInt() / 10.0
                incOrigin.add(0, h.copy(distanceFromOriginKm = d))
                excOrigin.removeAll { it.code == h.code }
            }
        }
        if (prefDestCode != null && incDest.none { it.code == prefDestCode }) {
            catalog.findStationHub(prefDestCode)?.let { h ->
                val d = (GeoUtils.haversineKm(destCoords, h.latitude to h.longitude) * 10.0).roundToInt() / 10.0
                incDest.add(0, h.copy(distanceFromDestKm = d))
                excDest.removeAll { it.code == h.code }
            }
        }
        // Dynamic station enrichment from bundled railways.db export when no curated rail hub sits nearby
        val knownCodes = catalog.hubs.map { it.code.uppercase() }.toSet() +
            incOrigin.map { it.code.uppercase() } + incDest.map { it.code.uppercase() }
        if (incOrigin.none { it.mode == TransportMode.RAIL && (it.distanceFromOriginKm ?: 999.0) <= 20.0 }) {
            catalog.nearbyDbRailHubs(origCoords, originRadiusKm, knownCodes, minTrains = 4, limit = 4).forEach { h ->
                val d = (GeoUtils.haversineKm(origCoords, h.latitude to h.longitude) * 10.0).roundToInt() / 10.0
                incOrigin.add(h.copy(distanceFromOriginKm = d))
            }
            incOrigin.sortBy { it.distanceFromOriginKm ?: 0.0 }
        }
        if (incDest.none { it.mode == TransportMode.RAIL && (it.distanceFromDestKm ?: 999.0) <= 20.0 }) {
            catalog.nearbyDbRailHubs(destCoords, destRadiusKm, knownCodes, minTrains = 4, limit = 4).forEach { h ->
                val d = (GeoUtils.haversineKm(destCoords, h.latitude to h.longitude) * 10.0).roundToInt() / 10.0
                incDest.add(h.copy(distanceFromDestKm = d))
            }
            incDest.sortBy { it.distanceFromDestKm ?: 0.0 }
        }

        val pairs = if (trainsWithinWindow && wantRail) {
            selectCandidatePairs(
                originCoords = origCoords,
                destCoords = destCoords,
                originHubs = incOrigin,
                destHubs = incDest,
                corridorCounts = catalog.corridorCounts,
                maxHubsPerMode = catalog.envConfig.maxHubsPerMode,
                preference = preference,
                maxRailPairs = maxRailPairs,
                preferredOriginCode = prefOriginCode,
                preferredDestCode = prefDestCode
            )
        } else {
            emptyList()
        }

        val (parsedClasses, parsedMax, parsedStrict) = parseClassChoice(classChoice)
        val overrideClasses = preferredClassesOverride?.takeIf { it.isNotEmpty() } ?: parsedClasses
        val maxClasses = if (preferredClassesOverride != null) null else parsedMax
        val strictClasses = strictClassesOverride ?: parsedStrict
        val effectiveClasses = overrideClasses ?: PREFERENCE_CLASS_ORDER[preference] ?: listOf("3A", "SL")

        val candidates = mutableListOf<RouteOption>()
        val wlFallbackRail = mutableListOf<RouteOption>()
        var deferredChecks = 0
        var retryAfterSec = 0
        var filteredUnviable = 0

        val fmCache = HashMap<String, LocalTransferLeg>()
        val lmCache = HashMap<String, LocalTransferLeg>()
        fun transfers(oHub: Hub, dHub: Hub): Pair<LocalTransferLeg, LocalTransferLeg> {
            val fm = fmCache.getOrPut(oHub.code) {
                GeoUtils.estimateLocalTransfer(origCoords, oHub, "first_mile", catalog.envConfig.firstMileRatePerKm)
            }
            val lm = lmCache.getOrPut(dHub.code) {
                GeoUtils.estimateLocalTransfer(destCoords, dHub, "last_mile", catalog.envConfig.firstMileRatePerKm)
            }
            return Pair(fm, lm)
        }

        fun tryAppend(oHub: Hub, dHub: Hub, fm: LocalTransferLeg, lm: LocalTransferLeg, leg: TransitLeg) {
            val totalCost = ((fm.costInr + leg.costInr + lm.costInr) * 100.0).roundToInt() / 100.0
            if (maxBudgetInr != null && totalCost > maxBudgetInr) return
            val bufMin = if (oHub.mode == TransportMode.FLIGHT) 90 else 20
            val totalDur = fm.durationMinutes + bufMin + leg.durationMinutes + lm.durationMinutes
            val option = RouteOption(
                originHub = oHub,
                destHub = dHub,
                firstMileLeg = fm,
                transitLeg = leg,
                lastMileLeg = lm,
                bufferMinutes = bufMin,
                totalCostInr = totalCost,
                totalDurationMinutes = totalDur,
                waitlistPenalty = calculateWaitlistPenalty(leg.availability)
            )
            if (!isViableAvailability(leg.availability)) {
                filteredUnviable++
                if (oHub.mode == TransportMode.RAIL && leg.availability.statusType != AvailabilityType.REGRET) {
                    wlFallbackRail.add(option)
                }
                return
            }
            candidates.add(option)
        }

        if (wantRail && useMock) {
            for ((oHub, dHub) in pairs) {
                val (fm, lm) = transfers(oHub, dHub)
                for (leg in mockTrainsForPair(oHub, dHub, travelDate, today)) {
                    if (strictClasses && leg.cabinOrClass !in effectiveClasses) continue
                    tryAppend(oHub, dHub, fm, lm, leg)
                }
            }
        } else if (wantRail && pairs.isNotEmpty()) {
            val tasksScored = mutableListOf<Pair<Double, Triple<Pair<Hub, Hub>, DiscoveredTrain, Double?>>>()
            var discoveryDeferred = 0
            var discoveryRetry = 0
            for ((idx, pair) in pairs.withIndex()) {
                val (oHub, dHub) = pair
                val (fm, lm) = transfers(oHub, dHub)
                val remBudget = maxBudgetInr?.let { it - (fm.costInr + lm.costInr) }
                if (remBudget != null && remBudget <= 0.0) continue
                val discovered = try {
                    irctcClient.discoverTrains(oHub.code, dHub.code, travelDate)
                } catch (sig: RateLimitSignal) {
                    discoveryDeferred = pairs.size - idx
                    discoveryRetry = maxOf(discoveryRetry, sig.waitSeconds)
                    break
                } catch (e: RuntimeException) {
                    val msg = (e.message ?: "").lowercase()
                    if ("auth failed" in msg || "credits" in msg) throw e
                    warnings.add("${oHub.code}→${dHub.code}: ${e.message}")
                    continue
                }
                for (tr in discovered) {
                    val oDist = oHub.distanceFromOriginKm ?: 0.0
                    val dDist = dHub.distanceFromDestKm ?: 0.0
                    val dPen = if (dDist <= 15.0) dDist else dDist * 1.8
                    val tierPen = if (oDist <= 8.0) (TIER_PRIORITY[oHub.tier] ?: 2) * 8.0 else if (oHub.tier == "regional") 35.0 else (TIER_PRIORITY[oHub.tier] ?: 2) * 10.0
                    val rankScore = (oDist + dPen + tierPen) * 10.0 + tr.durationMinutes * 0.1
                    tasksScored.add(Pair(rankScore, Triple(pair, tr, remBudget)))
                }
            }
            tasksScored.sortBy { it.first }
            val prioritized = tasksScored.take(maxTrainsTotal).map { it.second }
            val (legs, batchDeferred, batchRetry) = irctcClient.fetchPrioritizedBatch(
                tasks = prioritized,
                travelDate = travelDate,
                preferredClasses = effectiveClasses,
                maxClasses = maxClasses,
                strictClasses = strictClasses
            )
            deferredChecks = batchDeferred + discoveryDeferred
            retryAfterSec = maxOf(batchRetry, discoveryRetry)

            for ((oHub, dHub, leg) in legs) {
                if (strictClasses && leg.cabinOrClass !in effectiveClasses) continue
                val (fm, lm) = transfers(oHub, dHub)
                tryAppend(oHub, dHub, fm, lm, leg)
            }
        }

        // Live flights via Ignav (credit-optimized: top 1 airport pair, skipped if budget < 1500)
        if (wantFlight && !useMock && flightReady) {
            val cappedOrigAir = capHubsPerMode(incOrigin, isOrigin = true, limit = catalog.envConfig.maxHubsPerMode)
                .filter { it.mode == TransportMode.FLIGHT }
            val cappedDestAir = capHubsPerMode(incDest, isOrigin = false, limit = catalog.envConfig.maxHubsPerMode)
                .filter { it.mode == TransportMode.FLIGHT }
            val airScored = mutableListOf<Triple<Double, Hub, Hub>>()
            for (oAir in cappedOrigAir) {
                for (dAir in cappedDestAir) {
                    if (oAir.code == dAir.code) continue
                    val airKm = GeoUtils.haversineKm(Pair(oAir.latitude, oAir.longitude), Pair(dAir.latitude, dAir.longitude))
                    if (airKm < 180.0) continue
                    val s = (oAir.distanceFromOriginKm ?: 0.0) + (dAir.distanceFromDestKm ?: 0.0) * 1.5
                    airScored.add(Triple(s, oAir, dAir))
                }
            }
            airScored.sortBy { it.first }
            for ((_, oAir, dAir) in airScored.take(catalog.envConfig.maxFlightPairs)) {
                val (fm, lm) = transfers(oAir, dAir)
                val remBudget = maxBudgetInr?.let { it - (fm.costInr + lm.costInr) }
                if (remBudget != null && remBudget < 1500.0) continue
                runCatching {
                    flightClient.searchFlights(oAir, dAir, travelDate)
                }.onSuccess { legs ->
                    for (leg in legs) tryAppend(oAir, dAir, fm, lm, leg)
                }.onFailure { err ->
                    warnings.add("${oAir.code}→${dAir.code}: ${err.message}")
                }
            }
        }

        // 2-part broken rail fallback when direct viable rail routes < 6
        val directRailCount = candidates.count { it.transitLeg.mode == TransportMode.RAIL }
        if (directRailCount < MIN_RAIL_RESULTS && trainsWithinWindow && wantRail && railReady) {
            val origRail = incOrigin
                .filter { it.mode == TransportMode.RAIL }
                .sortedWith(compareBy({ if (it.tier == "major") 0 else 1 }, { it.distanceFromOriginKm ?: 999.0 }))
                .take(2)
            val destRail = incDest
                .filter { it.mode == TransportMode.RAIL }
                .sortedWith(compareBy({ if (it.tier == "major") 0 else 1 }, { it.distanceFromDestKm ?: 999.0 }))
                .take(2)
            val majorHubs = selectConnectingMajorHubs(
                originCoords = origCoords,
                destCoords = destCoords,
                originHubs = incOrigin,
                destHubs = incDest,
                catalog = catalog,
                originCityName = originLoc.name,
                destCityName = destLoc.name,
                maxHubs = 3
            )
            val maxTrainDate = today.plusDays(TRAIN_BOOKING_WINDOW_DAYS.toLong())
            val seenTwoPart = HashSet<String>()
            var twoPartAdded = 0

            fun tryAppendTwoPart(
                oHub: Hub,
                midHub: Hub,
                dHub: Hub,
                fm: LocalTransferLeg,
                lm: LocalTransferLeg,
                leg1: TransitLeg,
                leg2: TransitLeg,
                waitMin: Int
            ) {
                if (waitMin < MIN_CONNECTING_BUFFER_MINUTES || waitMin > MAX_CONNECTING_WAIT_MINUTES) return
                val totalCost = ((fm.costInr + leg1.costInr + leg2.costInr + lm.costInr) * 100.0).roundToInt() / 100.0
                if (maxBudgetInr != null && totalCost > maxBudgetInr) return
                val bufMin = 20
                val totalDur = fm.durationMinutes + bufMin + leg1.durationMinutes + waitMin + leg2.durationMinutes + lm.durationMinutes
                val p1 = calculateWaitlistPenalty(leg1.availability)
                val p2 = calculateWaitlistPenalty(leg2.availability)
                val penalty = ((max(p1, p2) + 0.15 * min(p1, p2) + 0.08) * 10000.0).roundToInt() / 10000.0
                val key = "${oHub.code}:${leg1.serviceId}:${leg1.cabinOrClass}:${midHub.code}:${dHub.code}:${leg2.serviceId}:${leg2.cabinOrClass}"
                if (!seenTwoPart.add(key)) return

                val option = RouteOption(
                    originHub = oHub,
                    destHub = dHub,
                    firstMileLeg = fm,
                    transitLeg = leg1,
                    lastMileLeg = lm,
                    transferHub = midHub,
                    connectingLeg = leg2,
                    transferBufferMinutes = waitMin,
                    bufferMinutes = bufMin,
                    totalCostInr = totalCost,
                    totalDurationMinutes = totalDur,
                    waitlistPenalty = penalty
                )
                if (!isViableAvailability(leg1.availability) || !isViableAvailability(leg2.availability)) {
                    filteredUnviable++
                    if (leg1.availability.statusType != AvailabilityType.REGRET &&
                        leg2.availability.statusType != AvailabilityType.REGRET
                    ) {
                        wlFallbackRail.add(option)
                    }
                    return
                }
                candidates.add(option)
                twoPartAdded++
            }

            if (origRail.isNotEmpty() && destRail.isNotEmpty() && majorHubs.isNotEmpty()) {
                if (useMock) {
                    for (oHub in origRail) {
                        for (midHub in majorHubs) {
                            val legs1 = mockTrainsForPair(oHub, midHub, travelDate, today).filter {
                                !strictClasses || it.cabinOrClass in effectiveClasses
                            }
                            if (legs1.isEmpty()) continue
                            for (dHub in destRail) {
                                val (fm, lm) = transfers(oHub, dHub)
                                for (leg1 in legs1) {
                                    val arr1Dt = leg1ArrivalDateTime(travelDate, leg1.departureTime, leg1.durationMinutes)
                                    val cDates = if (arr1Dt.hour >= 14) listOf(arr1Dt.toLocalDate(), arr1Dt.toLocalDate().plusDays(1)) else listOf(arr1Dt.toLocalDate())
                                    for (cDate in cDates) {
                                        if (cDate < travelDate || cDate > maxTrainDate) continue
                                        val legs2 = mockTrainsForPair(midHub, dHub, cDate, today).filter {
                                            !strictClasses || it.cabinOrClass in effectiveClasses
                                        }
                                        for (leg2 in legs2) {
                                            val waitMin = connectionWaitMinutes(arr1Dt, cDate, leg2.departureTime)
                                            tryAppendTwoPart(oHub, midHub, dHub, fm, lm, leg1, leg2, waitMin)
                                        }
                                    }
                                }
                            }
                        }
                    }
                } else {
                    val leg1Sched = HashMap<Pair<String, String>, List<DiscoveredTrain>>()
                    val leg2Targets = LinkedHashMap<Triple<String, String, LocalDate>, Triple<Hub, Hub, LocalDate>>()
                    for (oHub in origRail) {
                        for (midHub in majorHubs) {
                            val d1 = runCatching { irctcClient.discoverTrains(oHub.code, midHub.code, travelDate) }.getOrDefault(emptyList())
                            if (d1.isEmpty()) continue
                            leg1Sched[Pair(oHub.code, midHub.code)] = d1
                            for (tr1 in d1) {
                                val arr1Dt = leg1ArrivalDateTime(travelDate, tr1.depTime, tr1.durationMinutes)
                                val cDates = if (arr1Dt.hour >= 14) listOf(arr1Dt.toLocalDate(), arr1Dt.toLocalDate().plusDays(1)) else listOf(arr1Dt.toLocalDate())
                                for (dHub in destRail) {
                                    for (cDate in cDates) {
                                        if (!cDate.isBefore(travelDate) && !cDate.isAfter(maxTrainDate)) {
                                            leg2Targets[Triple(midHub.code, dHub.code, cDate)] = Triple(midHub, dHub, cDate)
                                        }
                                    }
                                }
                            }
                        }
                    }

                    val leg2Sched = HashMap<Triple<String, String, LocalDate>, List<DiscoveredTrain>>()
                    for ((k, target) in leg2Targets) {
                        val d2 = runCatching { irctcClient.discoverTrains(target.first.code, target.second.code, target.third) }.getOrDefault(emptyList())
                        if (d2.isNotEmpty()) leg2Sched[k] = d2
                    }

                    data class MatchedTwoPart(
                        val est: Double,
                        val oHub: Hub,
                        val midHub: Hub,
                        val dHub: Hub,
                        val tr1: DiscoveredTrain,
                        val tr2: DiscoveredTrain,
                        val leg2Date: LocalDate,
                        val waitMin: Int
                    )
                    val matched = mutableListOf<MatchedTwoPart>()
                    for (oHub in origRail) {
                        for (midHub in majorHubs) {
                            for (tr1 in leg1Sched[Pair(oHub.code, midHub.code)].orEmpty()) {
                                val arr1Dt = leg1ArrivalDateTime(travelDate, tr1.depTime, tr1.durationMinutes)
                                val cDates = if (arr1Dt.hour >= 14) listOf(arr1Dt.toLocalDate(), arr1Dt.toLocalDate().plusDays(1)) else listOf(arr1Dt.toLocalDate())
                                for (dHub in destRail) {
                                    for (cDate in cDates) {
                                        for (tr2 in leg2Sched[Triple(midHub.code, dHub.code, cDate)].orEmpty()) {
                                            val waitMin = connectionWaitMinutes(arr1Dt, cDate, tr2.depTime)
                                            if (waitMin < MIN_CONNECTING_BUFFER_MINUTES || waitMin > MAX_CONNECTING_WAIT_MINUTES) continue
                                            val est = (oHub.distanceFromOriginKm ?: 0.0) * 2.0 +
                                                (dHub.distanceFromDestKm ?: 0.0) * 3.0 +
                                                tr1.durationMinutes + waitMin + tr2.durationMinutes
                                            matched.add(MatchedTwoPart(est, oHub, midHub, dHub, tr1, tr2, cDate, waitMin))
                                        }
                                    }
                                }
                            }
                        }
                    }
                    matched.sortBy { it.est }
                    val topMatched = matched.take(12)
                    val fetchCap = maxOf(12, maxTrainsTotal)
                    val uniqueFetches = LinkedHashMap<String, Pair<Pair<Hub, Hub>, Pair<DiscoveredTrain, LocalDate>>>()
                    val admitted = mutableListOf<MatchedTwoPart>()
                    for (m in topMatched) {
                        val k1 = "${m.oHub.code}:${m.midHub.code}:$travelDate:${m.tr1.trainNo}"
                        val k2 = "${m.midHub.code}:${m.dHub.code}:${m.leg2Date}:${m.tr2.trainNo}"
                        val needed = (if (k1 in uniqueFetches) 0 else 1) + (if (k2 in uniqueFetches) 0 else 1)
                        if (uniqueFetches.size + needed > fetchCap && admitted.isNotEmpty()) break
                        uniqueFetches[k1] = Pair(Pair(m.oHub, m.midHub), Pair(m.tr1, travelDate))
                        uniqueFetches[k2] = Pair(Pair(m.midHub, m.dHub), Pair(m.tr2, m.leg2Date))
                        admitted.add(m)
                    }

                    val fetchedLegs = HashMap<String, MutableList<TransitLeg>>()
                    uniqueFetches.values.groupBy { it.second.second }.forEach { (tDate, group) ->
                        val batchTasks = group.map { Triple(it.first, it.second.first, maxBudgetInr) }
                        runCatching {
                            irctcClient.fetchPrioritizedBatch(batchTasks, tDate, effectiveClasses, maxClasses, strictClasses)
                        }.onSuccess { (legsOut, _, _) ->
                            for ((hA, hB, leg) in legsOut) {
                                fetchedLegs.getOrPut("${hA.code}:${hB.code}:$tDate:${leg.serviceId}") { mutableListOf() }.add(leg)
                            }
                        }
                    }

                    for (m in admitted) {
                        val legs1 = fetchedLegs["${m.oHub.code}:${m.midHub.code}:$travelDate:${m.tr1.trainNo}"].orEmpty()
                        val legs2 = fetchedLegs["${m.midHub.code}:${m.dHub.code}:${m.leg2Date}:${m.tr2.trainNo}"].orEmpty()
                        if (legs1.isNotEmpty() && legs2.isNotEmpty()) {
                            val (fm, lm) = transfers(m.oHub, m.dHub)
                            for (l1 in legs1) {
                                if (strictClasses && l1.cabinOrClass !in effectiveClasses) continue
                                for (l2 in legs2) {
                                    if (strictClasses && l2.cabinOrClass !in effectiveClasses) continue
                                    tryAppendTwoPart(m.oHub, m.midHub, m.dHub, fm, lm, l1, l2, m.waitMin)
                                }
                            }
                        }
                    }
                }
            }
            if (twoPartAdded > 0) {
                warnings.add("Direct viable rail routes < $MIN_RAIL_RESULTS; added $twoPartAdded broken 2-part rail route(s) via major hubs (≥90m buffer).")
            }
        }

        val railCount = candidates.count { it.transitLeg.mode == TransportMode.RAIL }
        if (railCount < MIN_RAIL_RESULTS && wlFallbackRail.isNotEmpty()) {
            val restored = wlFallbackRail
                .sortedWith(compareBy({ it.waitlistPenalty }, { it.totalDurationMinutes }, { it.totalCostInr }))
                .take(MIN_RAIL_RESULTS - railCount)
            candidates.addAll(restored)
            filteredUnviable = maxOf(0, filteredUnviable - restored.size)
            warnings.add("Relaxed waitlist limits for ${restored.size} option(s) to ensure at least $MIN_RAIL_RESULTS rail results.")
        }

        if (filteredUnviable > 0) {
            warnings.add("Hidden $filteredUnviable option(s) (REGRET or GNWL>40 / RLWL≥20 / PQWL≥15 / TQWL≥10).")
        }

        val enrichedCandidates = candidates.map { enrichTimingAndRisk(it, travelDate) }
        var ranked = scoreRoutes(enrichedCandidates, preference, timeWindow)
        val hasWindow = timeWindow.departAfter.isNotBlank() || timeWindow.departBefore.isNotBlank() ||
            timeWindow.arriveAfter.isNotBlank() || timeWindow.arriveBefore.isNotBlank()
        if (hasWindow) {
            val matching = ranked.filter { it.timeWindowMatch }
            if (timeWindow.strict) {
                val dropped = ranked.size - matching.size
                ranked = matching.mapIndexed { idx, r -> r.copy(rank = idx + 1) }
                if (dropped > 0) warnings.add("Strict time window hid $dropped off-window route(s).")
            } else if (matching.isEmpty() && ranked.isNotEmpty()) {
                warnings.add("No routes matched your time window strictly; showing closest alternatives ranked by window fit.")
            }
        }
        val hasNextDayLeg2 = ranked.any { r ->
            r.transferHub != null && r.connectingLeg != null &&
                leg1ArrivalDateTime(travelDate, r.transitLeg.departureTime, r.transitLeg.durationMinutes).toLocalDate() > travelDate
        }
        val bookingInfo = computeBookingReminders(travelDate, today, hasNextDayLeg2)

        return OptimizationResult(
            originCity = originLoc,
            destCity = destLoc,
            routes = ranked,
            includedOriginHubs = incOrigin,
            excludedOriginHubs = excOrigin,
            includedDestHubs = incDest,
            excludedDestHubs = excDest,
            daysAhead = daysAhead,
            deferredRailChecks = deferredChecks,
            retryAfterSeconds = retryAfterSec,
            bookingInfo = bookingInfo,
            warnings = warnings
        )
    }
}
