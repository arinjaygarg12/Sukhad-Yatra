package com.journeyoptimizer.app

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.io.ByteArrayOutputStream
import java.io.InputStream
import java.io.InputStreamReader
import java.net.HttpURLConnection
import java.net.URI
import java.net.URL
import java.net.URLEncoder
import java.nio.charset.StandardCharsets
import java.time.LocalDate
import java.time.format.DateTimeFormatter
import kotlin.math.*

object SecurityUtils {
    private const val MAX_HTTP_BYTES = 2_000_000
    private val BEARER_RE = Regex("(Bearer\\s+)[A-Za-z0-9._\\-]+", RegexOption.IGNORE_CASE)
    private val KV_SECRET_RE = Regex("((?:api[_-]?key|x-api-key|token|secret)\\s*[=:]\\s*)[^\\s,;'\\\"]+", RegexOption.IGNORE_CASE)

    fun isSafeApiUrl(rawUrl: String): Boolean {
        val trimmed = rawUrl.trim()
        if (trimmed.isEmpty()) return false
        return runCatching {
            val uri = URI(trimmed)
            val scheme = uri.scheme?.lowercase().orEmpty()
            val host = uri.host?.lowercase().orEmpty()
            when {
                scheme == "https" -> host.isNotEmpty()
                scheme == "http" -> host in setOf("localhost", "127.0.0.1", "10.0.2.2", "::1")
                else -> false
            }
        }.getOrDefault(false)
    }

    fun readBounded(stream: InputStream?, maxBytes: Int = MAX_HTTP_BYTES): String {
        if (stream == null) return ""
        return stream.use { input ->
            val out = ByteArrayOutputStream()
            val buf = ByteArray(4096)
            var total = 0
            while (true) {
                val n = input.read(buf)
                if (n <= 0) break
                total += n
                if (total > maxBytes) {
                    error("Response exceeded maximum allowed size.")
                }
                out.write(buf, 0, n)
            }
            String(out.toByteArray(), StandardCharsets.UTF_8)
        }
    }

    fun redactSecrets(msg: String, env: EnvConfig? = null): String {
        var out = msg
        if (env != null) {
            listOf(env.irctcDevApiKey, env.ignavApiKey, env.appClientToken)
                .filter { it.length >= 4 }
                .forEach { sec -> out = out.replace(sec, "[REDACTED]") }
        }
        out = BEARER_RE.replace(out, "$1[REDACTED]")
        out = KV_SECRET_RE.replace(out, "$1[REDACTED]")
        return out.take(300)
    }
}

object GeoUtils {
    fun haversineKm(a: Pair<Double, Double>, b: Pair<Double, Double>): Double {
        val r = 6371.0
        val lat1 = Math.toRadians(a.first)
        val lon1 = Math.toRadians(a.second)
        val lat2 = Math.toRadians(b.first)
        val lon2 = Math.toRadians(b.second)
        val dLat = lat2 - lat1
        val dLon = lon2 - lon1
        val h = sin(dLat / 2).pow(2.0) + cos(lat1) * cos(lat2) * sin(dLon / 2).pow(2.0)
        return 2.0 * r * asin(sqrt(h))
    }

    fun estimateLocalTransfer(
        cityCoords: Pair<Double, Double>,
        hub: Hub,
        direction: String,
        ratePerKm: Double
    ): LocalTransferLeg {
        val straightKm = haversineKm(cityCoords, Pair(hub.latitude, hub.longitude))
        val roadKm = if (straightKm == 0.0) 0.0 else (straightKm * 1.25 * 10.0).roundToInt() / 10.0
        val durationMin = if (roadKm == 0.0) 0 else maxOf(5, ((roadKm / 32.0) * 60.0).roundToInt())
        val cost = ((roadKm * ratePerKm) * 100.0).roundToInt() / 100.0
        return LocalTransferLeg(
            hubCode = hub.code,
            direction = direction,
            label = "Bus + Auto (std. ₹${ratePerKm.toInt()}/km)",
            roadDistanceKm = roadKm,
            durationMinutes = durationMin,
            costInr = cost
        )
    }

    fun estimateIrctcFare(classCode: String, distanceKm: Int, trainType: String = "Exp"): Double {
        val km = maxOf(50.0, distanceKm.toDouble())
        val cls = classCode.trim().uppercase()
        val t = trainType.trim().lowercase()
        val isSf = t in setOf("sf", "raj", "drnt", "shtb", "jshtb", "skr", "vb", "gr", "superfast")
        val sfLow = if (isSf) 30.0 else 0.0
        val sfAc = if (isSf) 45.0 else 0.0

        var fare = when (cls) {
            "2S" -> maxOf(45.0, 28.0 + 0.34 * km + 15.0 + if (isSf) 15.0 else 0.0)
            "SL" -> maxOf(145.0, 95.0 + 0.50 * km + 20.0 + sfLow)
            "3E" -> maxOf(380.0, (190.0 + 1.24 * km + 40.0 + sfAc) * 1.05)
            "3A" -> maxOf(440.0, (220.0 + 1.38 * km + 40.0 + sfAc) * 1.05)
            "2A" -> maxOf(650.0, (310.0 + 2.02 * km + 50.0 + sfAc) * 1.05)
            "1A" -> maxOf(1150.0, (520.0 + 3.45 * km + 60.0 + if (isSf) 75.0 else 0.0) * 1.05)
            "CC" -> maxOf(260.0, (140.0 + 1.35 * km + 40.0 + sfAc) * 1.05)
            "EC" -> maxOf(580.0, (280.0 + 2.65 * km + 60.0 + if (isSf) 75.0 else 0.0) * 1.05)
            else -> maxOf(250.0, 150.0 + 1.20 * km)
        }
        if (t == "gr" && cls == "3A") fare *= 0.72
        else if (t in setOf("raj", "shtb", "drnt", "vb")) fare *= 1.22
        return ((fare / 5.0).roundToInt() * 5).toDouble()
    }
}

class AssetCatalog(context: Context) {
    val envConfig: EnvConfig
    val cities: List<CityLocation>
    val hubs: List<Hub>
    val stations: List<CitySearchItem>
    val stationCount: Int
    val corridorCounts: Map<String, Int>
    private val stationsByCode: Map<String, CitySearchItem>

    init {
        val am = context.assets
        val rawEnv = runCatching {
            am.open("env.txt").bufferedReader().use { it.readText() }
        }.getOrDefault("")
        envConfig = EnvConfig.parse(rawEnv)

        cities = parseCitiesCsv(am.open("india_cities.csv").bufferedReader().readLines())
        hubs = parseHubsCsv(am.open("india_hubs.csv").bufferedReader().readLines())
        stations = runCatching {
            parseStationsCsv(am.open("india_stations.csv").bufferedReader().readLines())
        }.getOrDefault(emptyList())
        stationCount = stations.size
        stationsByCode = stations.mapNotNull { st -> st.code?.let { it.uppercase() to st } }.toMap()

        val counts = HashMap<String, Int>(6000)
        runCatching {
            val jsonText = am.open("corridor_counts.json").bufferedReader().use { it.readText() }
            val obj = JSONObject(jsonText)
            val keys = obj.keys()
            while (keys.hasNext()) {
                val k = keys.next()
                counts[k] = obj.optInt(k, 0)
            }
        }
        corridorCounts = counts
    }

    fun findStationByCode(code: String): CitySearchItem? =
        stationsByCode[code.trim().uppercase()]

    fun findStationHub(code: String): Hub? {
        val st = findStationByCode(code) ?: return null
        val tier = when {
            st.trainCount >= 60 -> "major"
            st.trainCount >= 18 -> "junction"
            else -> "regional"
        }
        val cleanCity = st.name
            .replace(Regex("\\s+(Jn|Junction|Cantt|Central|Terminus|Town|City|Road|Halt)$", RegexOption.IGNORE_CASE), "")
            .trim()
            .ifEmpty { st.name }
        return Hub(
            code = st.code ?: return null,
            name = st.name,
            city = cleanCity,
            state = st.state,
            mode = TransportMode.RAIL,
            tier = tier,
            latitude = st.latitude,
            longitude = st.longitude
        )
    }

    fun nearbyDbRailHubs(
        pointCoords: Pair<Double, Double>,
        maxRadiusKm: Double,
        existingCodes: Set<String> = emptySet(),
        minTrains: Int = 4,
        limit: Int = 4
    ): List<Hub> {
        if (maxRadiusKm <= 0.0 || stations.isEmpty()) return emptyList()
        val lat0 = pointCoords.first
        val lon0 = pointCoords.second
        val latDelta = maxRadiusKm / 111.0
        val cosLat = maxOf(0.15, cos(Math.toRadians(lat0)))
        val lonDelta = maxRadiusKm / (111.0 * cosLat)
        val skip = existingCodes.map { it.uppercase() }.toSet()

        val matches = mutableListOf<Pair<Double, CitySearchItem>>()
        for (st in stations) {
            if (st.trainCount < minTrains) continue
            val code = st.code?.uppercase() ?: continue
            if (code in skip) continue
            if (st.latitude < lat0 - latDelta || st.latitude > lat0 + latDelta) continue
            if (st.longitude < lon0 - lonDelta || st.longitude > lon0 + lonDelta) continue
            val dist = GeoUtils.haversineKm(pointCoords, st.latitude to st.longitude)
            if (dist <= maxRadiusKm) matches.add(dist to st)
        }
        matches.sortBy { (dist, st) -> dist - minOf(18.0, st.trainCount * 0.25) }
        return matches.take(limit).mapNotNull { (_, st) -> st.code?.let { findStationHub(it) } }
    }

    fun resolveCity(query: String, stationCode: String? = null): CityLocation {
        var cleaned = query.trim().replace(Regex("\\s+"), " ")
        var explicitCode = stationCode?.trim()?.uppercase().orEmpty()

        val parenMatch = SUFFIX_CODE_RE.matchEntire(cleaned)
        if (parenMatch != null) {
            if (explicitCode.isEmpty()) explicitCode = parenMatch.groupValues[2].uppercase()
            cleaned = parenMatch.groupValues[1].trim()
        }

        // 0. Explicit station code selected from autocomplete always wins
        if (explicitCode.isNotEmpty()) {
            findStationByCode(explicitCode)?.let { st ->
                return CityLocation(
                    name = st.name,
                    state = st.state,
                    latitude = st.latitude,
                    longitude = st.longitude,
                    aliases = listOfNotNull(st.code)
                )
            }
        }

        val needle = cleaned.lowercase()
        val needleNorm = normalizeSearchText(cleaned)
        require(needle.isNotEmpty()) { "Station or city name cannot be empty." }

        // 1. Exact curated city or alias match
        cities.firstOrNull { city ->
            city.name.lowercase() == needle || city.aliases.any { it.lowercase() == needle }
        }?.let { return it }

        // 2. Exact station code or station name/alias from india_stations.csv (railways.db)
        findStationByCode(cleaned.uppercase())?.let { st ->
            return CityLocation(
                name = st.name,
                state = st.state,
                latitude = st.latitude,
                longitude = st.longitude,
                aliases = listOfNotNull(st.code)
            )
        }
        val exactStationHits = stations.filter { st ->
            val nNorm = normalizeSearchText(st.name)
            nNorm == needleNorm ||
                nNorm == "$needleNorm jn" ||
                nNorm == "$needleNorm railway station" ||
                st.aliases.any { normalizeSearchText(it) == needleNorm }
        }
        if (exactStationHits.isNotEmpty()) {
            val top = exactStationHits.sortedWith(
                compareBy({ if (normalizeSearchText(it.name) == needleNorm) 0 else 1 }, { -it.trainCount })
            ).first()
            return CityLocation(
                name = top.name,
                state = top.state,
                latitude = top.latitude,
                longitude = top.longitude,
                aliases = listOfNotNull(top.code)
            )
        }

        // 3. Single curated city prefix match (preserves e.g. 'beng' -> 'Bengaluru')
        val prefix = cities.filter { city ->
            city.name.lowercase().startsWith(needle) ||
                city.aliases.any { it.lowercase().startsWith(needle) }
        }
        if (prefix.size == 1) return prefix.first()

        // 4. Best prefix match across all 8,111 railway stations
        if (prefix.isEmpty() && stations.isNotEmpty()) {
            val dbHit = searchStations(cleaned, limit = 5, includePlaces = false).firstOrNull { st ->
                val nn = normalizeSearchText(st.name)
                nn.startsWith("$needleNorm ") || nn.startsWith(needleNorm)
            }
            if (dbHit != null) {
                return CityLocation(
                    name = dbHit.name,
                    state = dbHit.state,
                    latitude = dbHit.latitude,
                    longitude = dbHit.longitude,
                    aliases = listOfNotNull(dbHit.code)
                )
            }
        }

        if (prefix.size > 1) {
            error("Ambiguous location '$query'; try one of: ${prefix.take(5).joinToString { it.name }}.")
        }
        error("Unknown station or city '$query'. Pick a station from autocomplete.")
    }

    fun searchStations(
        query: String,
        limit: Int = 15,
        includePlaces: Boolean = true
    ): List<CitySearchItem> {
        val cap = limit.coerceIn(1, 40)
        val needleNorm = normalizeSearchText(query)
        val out = mutableListOf<CitySearchItem>()
        val seenKeys = mutableSetOf<String>()
        val seenCodes = mutableSetOf<String>()

        if (needleNorm.isEmpty()) {
            if (stations.isNotEmpty()) return stations.take(cap)
            return if (includePlaces) {
                cities.sortedBy { it.name }.take(cap).map { c ->
                    CitySearchItem(c.name, c.state, c.latitude, c.longitude, "city", null, 0, c.aliases)
                }
            } else emptyList()
        }

        val tokens = needleNorm.split(' ')
        val scored = mutableListOf<Pair<Triple<Int, Int, Int>, CitySearchItem>>()
        val fuzzyCandidates = mutableListOf<CitySearchItem>()

        for (st in stations) {
            val nNorm = normalizeSearchText(st.name)
            val cNorm = st.code?.lowercase().orEmpty()
            val sNorm = normalizeSearchText(st.state)
            val alNorms = st.aliases.map { normalizeSearchText(it) }
            val allNames = listOf(nNorm) + alNorms
            val words = ("$nNorm ${alNorms.joinToString(" ")} $cNorm $sNorm").split(' ').filter { it.isNotEmpty() }

            val rank: Int? = when {
                needleNorm == cNorm -> 0
                needleNorm == nNorm || needleNorm in alNorms -> 0
                nNorm.startsWith(needleNorm) || alNorms.any { it.startsWith(needleNorm) } -> 1
                cNorm.startsWith(needleNorm) -> 2
                tokens.size > 1 && tokens.all { tok -> words.any { it.startsWith(tok) } } -> 3
                allNames.any { " $needleNorm" in it } -> 3
                allNames.any { needleNorm in it } || (needleNorm.length >= 3 && needleNorm in sNorm) -> 4
                else -> null
            }
            if (rank != null) {
                val tieLen = if (rank == 0 && needleNorm == cNorm) 0 else st.name.length
                scored.add(Triple(rank, -st.trainCount, tieLen) to st)
            } else if (needleNorm.length >= 3 && st.trainCount >= 3) {
                fuzzyCandidates.add(st)
            }
        }

        scored.sortWith(compareBy({ it.first.first }, { it.first.second }, { it.first.third }, { it.second.name }))
        for ((_, st) in scored) {
            val code = st.code?.uppercase()
            val key = "${normalizeSearchText(st.name)}|${normalizeSearchText(st.state)}"
            if (key in seenKeys || (code != null && code in seenCodes)) continue
            out.add(st)
            seenKeys.add(key)
            if (code != null) seenCodes.add(code)
            if (out.size >= cap) break
        }

        // Typo-tolerant fallback when direct station matches are sparse
        if (out.size < minOf(5, cap) && needleNorm.length >= 3 && fuzzyCandidates.isNotEmpty()) {
            val firstCh = needleNorm.first()
            val twoCh = needleNorm.take(2)
            val fuzzy = mutableListOf<Pair<Pair<Double, Int>, CitySearchItem>>()
            for (st in fuzzyCandidates) {
                val code = st.code?.uppercase()
                if (code != null && code in seenCodes) continue
                val pool = listOf(normalizeSearchText(st.name)) + st.aliases.map { normalizeSearchText(it) }
                if (pool.none { cand ->
                        val head = cand.substringBefore(' ')
                        kotlin.math.abs(head.length - tokens[0].length) <= 2 &&
                            (cand.startsWith(firstCh) || twoCh in cand)
                    }
                ) continue
                var best = 0.0
                for (cand in pool) {
                    if (cand.isEmpty()) continue
                    best = maxOf(best, similarityRatio(needleNorm, cand))
                    if (tokens.size == 1) {
                        val head = cand.substringBefore(' ')
                        if (head.isNotEmpty()) best = maxOf(best, similarityRatio(needleNorm, head))
                    }
                }
                if (best >= 0.72) fuzzy.add((best to st.trainCount) to st)
            }
            fuzzy.sortWith(compareByDescending<Pair<Pair<Double, Int>, CitySearchItem>> { it.first.first }.thenByDescending { it.first.second })
            for ((_, st) in fuzzy) {
                out.add(st)
                if (out.size >= cap) break
            }
        }

        // Supplement with curated cities not covered by railway stations (e.g. Leh, Gangtok, Port Blair)
        if (includePlaces && out.size < cap) {
            for (c in cities) {
                val cNorm = normalizeSearchText(c.name)
                val alNorms = c.aliases.map { normalizeSearchText(it) }
                val hit = cNorm.startsWith(needleNorm) || alNorms.any { it.startsWith(needleNorm) } ||
                    needleNorm in cNorm || alNorms.any { needleNorm in it }
                if (!hit) continue
                val covered = out.any { ex ->
                    normalizeSearchText(ex.name) == cNorm || ex.aliases.any { normalizeSearchText(it) == cNorm }
                }
                if (covered) continue
                val key = "$cNorm|${normalizeSearchText(c.state)}"
                if (key in seenKeys) continue
                out.add(CitySearchItem(c.name, c.state, c.latitude, c.longitude, "city", null, 0, c.aliases))
                seenKeys.add(key)
                if (out.size >= cap) break
            }
        }

        return out.take(cap)
    }

    fun searchLocalCities(query: String, limit: Int = 10): List<CitySearchItem> =
        searchStations(query, limit = limit, includePlaces = true)

    companion object {
        private val SUFFIX_CODE_RE = Regex("^(.*?)\\s*\\(([A-Za-z0-9]{1,10})\\)\\s*$")
        private val PUNCT_RE = Regex("[^a-z0-9]+")

        internal fun normalizeSearchText(text: String): String =
            PUNCT_RE.replace(text.lowercase(), " ").trim().replace(Regex("\\s+"), " ")

        internal fun similarityRatio(a: String, b: String): Double {
            if (a == b) return 1.0
            if (a.isEmpty() || b.isEmpty()) return 0.0
            val maxLen = maxOf(a.length, b.length)
            var prev = IntArray(b.length + 1) { it }
            var curr = IntArray(b.length + 1)
            for (i in 1..a.length) {
                curr[0] = i
                for (j in 1..b.length) {
                    val cost = if (a[i - 1] == b[j - 1]) 0 else 1
                    curr[j] = minOf(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost)
                }
                val tmp = prev; prev = curr; curr = tmp
            }
            return 1.0 - (prev[b.length].toDouble() / maxLen)
        }

        private fun parseCsvRow(line: String): List<String> {
            val cols = mutableListOf<String>()
            val sb = StringBuilder()
            var inQuotes = false
            for (ch in line) {
                when {
                    ch == '"' -> inQuotes = !inQuotes
                    ch == ',' && !inQuotes -> {
                        cols.add(sb.toString().trim())
                        sb.clear()
                    }
                    else -> sb.append(ch)
                }
            }
            cols.add(sb.toString().trim())
            return cols
        }

        private fun parseStationsCsv(lines: List<String>): List<CitySearchItem> {
            if (lines.isEmpty()) return emptyList()
            val header = parseCsvRow(lines.first()).withIndex().associate { it.value to it.index }
            return lines.drop(1).mapNotNull { line ->
                if (line.isBlank()) return@mapNotNull null
                val row = parseCsvRow(line)
                val code = row.getOrNull(header["code"] ?: 0)?.uppercase().orEmpty()
                val name = row.getOrNull(header["name"] ?: 1)?.trim().orEmpty()
                if (code.isEmpty() || name.isEmpty()) return@mapNotNull null
                val lat = row.getOrNull(header["latitude"] ?: 3)?.toDoubleOrNull() ?: return@mapNotNull null
                val lon = row.getOrNull(header["longitude"] ?: 4)?.toDoubleOrNull() ?: return@mapNotNull null
                val trainCount = row.getOrNull(header["train_count"] ?: 5)?.toIntOrNull() ?: 0
                val aliasesRaw = row.getOrNull(header["aliases"] ?: 6).orEmpty()
                CitySearchItem(
                    name = name,
                    state = row.getOrNull(header["state"] ?: 2).orEmpty(),
                    latitude = lat,
                    longitude = lon,
                    source = "station",
                    code = code,
                    trainCount = trainCount,
                    aliases = aliasesRaw.split('|').map { it.trim() }.filter { it.isNotEmpty() }
                )
            }
        }

        private fun parseCitiesCsv(lines: List<String>): List<CityLocation> {
            if (lines.isEmpty()) return emptyList()
            val header = parseCsvRow(lines.first()).withIndex().associate { it.value to it.index }
            return lines.drop(1).mapNotNull { line ->
                if (line.isBlank()) return@mapNotNull null
                val row = parseCsvRow(line)
                val name = row.getOrNull(header["city"] ?: 0)?.trim().orEmpty()
                if (name.isEmpty()) return@mapNotNull null
                val aliasesRaw = row.getOrNull(header["aliases"] ?: 4).orEmpty()
                CityLocation(
                    name = name,
                    state = row.getOrNull(header["state"] ?: 1).orEmpty(),
                    latitude = row.getOrNull(header["latitude"] ?: 2)?.toDoubleOrNull() ?: return@mapNotNull null,
                    longitude = row.getOrNull(header["longitude"] ?: 3)?.toDoubleOrNull() ?: return@mapNotNull null,
                    aliases = aliasesRaw.split('|').map { it.trim() }.filter { it.isNotEmpty() }
                )
            }
        }

        private fun parseHubsCsv(lines: List<String>): List<Hub> {
            if (lines.isEmpty()) return emptyList()
            val header = parseCsvRow(lines.first()).withIndex().associate { it.value to it.index }
            return lines.drop(1).mapNotNull { line ->
                if (line.isBlank()) return@mapNotNull null
                val row = parseCsvRow(line)
                val code = row.getOrNull(header["code"] ?: 0)?.uppercase().orEmpty()
                if (code.isEmpty()) return@mapNotNull null
                val modeStr = row.getOrNull(header["mode"] ?: 4)?.lowercase().orEmpty()
                val mode = if (modeStr == "flight") TransportMode.FLIGHT else TransportMode.RAIL
                Hub(
                    code = code,
                    name = row.getOrNull(header["name"] ?: 1).orEmpty(),
                    city = row.getOrNull(header["city"] ?: 2).orEmpty(),
                    state = row.getOrNull(header["state"] ?: 3).orEmpty(),
                    mode = mode,
                    tier = row.getOrNull(header["tier"] ?: 5)?.lowercase().orEmpty().ifEmpty { "major" },
                    latitude = row.getOrNull(header["latitude"] ?: 6)?.toDoubleOrNull() ?: return@mapNotNull null,
                    longitude = row.getOrNull(header["longitude"] ?: 7)?.toDoubleOrNull() ?: return@mapNotNull null
                )
            }
        }
    }
}

class RateLimitSignal(
    val waitSeconds: Int,
    val partialLegs: List<TransitLeg> = emptyList()
) : RuntimeException("Rate limit window reached; retry after ${waitSeconds}s.")

class CaptchaRequiredSignal(message: String) : RuntimeException(message)

object IrctcParsers {
    private val WEEKDAYS = listOf("mon", "tue", "wed", "thu", "fri", "sat", "sun")
    private val NUM_RE = Regex("(\\d+)")
    private val FLOAT_RE = Regex("(\\d+(?:\\.\\d+)?)")
    private val TIME_RE = Regex("(\\d{1,2}):(\\d{2})")
    private val DUR_HM_RE = Regex("(?:(\\d+)\\s*h)?\\s*(?:(\\d+)\\s*m)?", RegexOption.IGNORE_CASE)

    fun parseAvailability(rawStatus: String?, availableSeats: Int? = null): AvailabilityStatus {
        val text = rawStatus?.trim()?.uppercase().orEmpty()
        if (text.isEmpty()) {
            return if (availableSeats != null && availableSeats > 0) AvailabilityStatus.available(availableSeats)
            else AvailabilityStatus.regret()
        }
        val quotaPrefix = listOf("GNWL", "RLWL", "PQWL", "TQWL").firstOrNull { it in text }
        val effective = if ('/' in text) text.substringAfterLast('/').trim() else text
        if ("REGRET" in effective || "NOT AVAILABLE" in effective || "CANCELLED" in effective ||
            ("REGRET" in text && NUM_RE.find(effective) == null)
        ) {
            return AvailabilityStatus.regret()
        }

        if ("AVAILABLE" in effective || "CURR_AVBL" in effective || Regex("\\bAVL\\b").containsMatchIn(effective)) {
            val seats = if (availableSeats != null && availableSeats > 0) availableSeats
            else NUM_RE.find(effective)?.groupValues?.get(1)?.toIntOrNull() ?: 1
            return AvailabilityStatus.available(maxOf(1, seats))
        }
        if (Regex("\\bCNF\\b").containsMatchIn(effective) || "CONFIRM" in effective) {
            return if (availableSeats != null && availableSeats > 0) AvailabilityStatus.available(availableSeats)
            else AvailabilityStatus.confirmed(1, "CNF")
        }
        if ("RAC" in effective) {
            val pos = NUM_RE.find(effective)?.groupValues?.get(1)?.toIntOrNull() ?: 1
            return AvailabilityStatus.rac(maxOf(1, pos))
        }
        if ("WL" in effective || "WAITLIST" in effective) {
            val pos = NUM_RE.find(effective)?.groupValues?.get(1)?.toIntOrNull() ?: 1
            val type = when (quotaPrefix) {
                "GNWL" -> AvailabilityType.GNWL
                "RLWL" -> AvailabilityType.RLWL
                "PQWL" -> AvailabilityType.PQWL
                "TQWL" -> AvailabilityType.TQWL
                else -> AvailabilityType.WL
            }
            return AvailabilityStatus.waitlist(maxOf(1, pos), type)
        }
        return AvailabilityStatus.regret()
    }

    fun normalizeIsoDate(raw: String?): String? {
        val text = raw?.trim().orEmpty()
        if (text.isEmpty()) return null
        val formats = listOf("yyyy-MM-dd", "dd-MM-yyyy", "dd/MM/yyyy", "d-M-yyyy")
        for (pattern in formats) {
            runCatching {
                return LocalDate.parse(text, DateTimeFormatter.ofPattern(pattern)).toString()
            }
        }
        return null
    }

    fun normalizeHhmm(raw: String?): String {
        val cleaned = raw?.trim()?.replace('.', ':').orEmpty()
        val m = TIME_RE.find(cleaned) ?: return "00:00"
        val h = (m.groupValues[1].toIntOrNull() ?: 0) % 24
        val min = (m.groupValues[2].toIntOrNull() ?: 0) % 60
        return "%02d:%02d".format(h, min)
    }

    fun parseDurationMinutes(rawDuration: Any?, depHhmm: String, arrHhmm: String): Int {
        if (rawDuration is Number && rawDuration.toDouble() > 0) {
            return rawDuration.toDouble().roundToInt()
        }
        val text = rawDuration?.toString()?.trim().orEmpty()
        if (text.isNotEmpty()) {
            text.toIntOrNull()?.takeIf { it > 0 }?.let { return it }
            if (':' in text && !text.contains('h', ignoreCase = true)) {
                val parts = text.split(':', limit = 2)
                val h = parts[0].trim().toIntOrNull()
                val m = parts.getOrNull(1)?.trim()?.take(2)?.toIntOrNull()
                if (h != null && m != null && (h * 60 + m) > 0) return h * 60 + m
            }
            val hm = DUR_HM_RE.matchEntire(text)
            if (hm != null && (hm.groupValues[1].isNotEmpty() || hm.groupValues[2].isNotEmpty())) {
                val mins = (hm.groupValues[1].toIntOrNull() ?: 0) * 60 + (hm.groupValues[2].toIntOrNull() ?: 0)
                if (mins > 0) return mins
            }
        }
        val dParts = depHhmm.split(':')
        val aParts = arrHhmm.split(':')
        val depMin = dParts[0].toInt() * 60 + dParts[1].toInt()
        val arrMin = aParts[0].toInt() * 60 + aParts[1].toInt()
        var diff = arrMin - depMin
        if (diff <= 0) diff += 24 * 60
        return maxOf(1, diff)
    }

    fun runsOnDate(runningDays: Any?, target: LocalDate, dayOffset: Int = 0): Boolean {
        val sourceDate = target.minusDays(maxOf(0, dayOffset).toLong())
        val key = WEEKDAYS[sourceDate.dayOfWeek.value - 1]
        when (runningDays) {
            is JSONObject -> {
                val it = runningDays.keys()
                while (it.hasNext()) {
                    val k = it.next()
                    if (k.trim().lowercase().take(3) == key) {
                        val v = runningDays.opt(k)
                        if (v is Boolean) return v
                    }
                }
                return true
            }
            is JSONArray -> {
                if (runningDays.length() == 0) return true
                val tokens = (0 until runningDays.length())
                    .map { runningDays.optString(it).trim().lowercase() }
                    .filter { it.isNotEmpty() }
                    .toSet()
                if (tokens.any { it in setOf("daily", "all", "everyday") }) return true
                val shorts = tokens.map { it.take(3) }.toSet()
                if (shorts.any { it in WEEKDAYS }) return key in shorts
                return true
            }
            else -> return true
        }
    }

    fun parseDistanceKm(raw: Any?): Int {
        if (raw is Number && raw.toDouble() > 0) return raw.toDouble().roundToInt()
        val text = raw?.toString()?.replace(",", "")?.trim().orEmpty()
        val m = FLOAT_RE.find(text) ?: return 500
        return m.groupValues[1].toDoubleOrNull()?.roundToInt()?.takeIf { it > 0 } ?: 500
    }
}

class IrctcDevClient(
    private val env: EnvConfig,
    private val cache: ApiDiskCache
) {
    companion object {
        private const val SEARCH_TTL_SEC = 24 * 3600.0
        private const val AVAIL_TTL_SEC = 30 * 60.0
    }

    fun apiReady(): Boolean = env.irctcDevApiKey.isNotEmpty()

    private fun getJson(path: String, params: Map<String, String>): JSONObject {
        check(env.irctcDevApiKey.isNotEmpty()) {
            "IRCTC_DEV_API_KEY is missing in bundled .env."
        }
        check(SecurityUtils.isSafeApiUrl(env.irctcDevBaseUrl)) {
            "Unsafe IRCTC_DEV_BASE_URL scheme."
        }
        val query = params.entries.sortedBy { it.key }.joinToString("&") { (k, v) ->
            "${URLEncoder.encode(k, "UTF-8")}=${URLEncoder.encode(v, "UTF-8")}"
        }
        val conn = (URL("${env.irctcDevBaseUrl}$path?$query").openConnection() as HttpURLConnection).apply {
            requestMethod = "GET"
            connectTimeout = 15_000
            readTimeout = 15_000
            setRequestProperty("x-api-key", env.irctcDevApiKey)
            setRequestProperty("accept", "application/json")
        }
        try {
            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val body = SecurityUtils.readBounded(stream)
            if (code !in 200..299) {
                val detail = runCatching {
                    val obj = JSONObject(body)
                    obj.optString("message").ifEmpty { obj.optString("error") }
                }.getOrDefault("")
                if (code == 401 || code == 403) {
                    error("irctc.dev auth failed (HTTP $code): ${detail.ifEmpty { "check IRCTC_DEV_API_KEY" }}")
                }
                if (code == 429) {
                    throw RateLimitSignal(62)
                }
                if (code == 402) {
                    error("irctc.dev credits exhausted (HTTP 402): $detail")
                }
                error("irctc.dev HTTP $code: ${detail.ifEmpty { conn.responseMessage }}")
            }
            return JSONObject(body)
        } finally {
            conn.disconnect()
        }
    }

    fun discoverTrains(originCode: String, destCode: String, travelDate: LocalDate): List<DiscoveredTrain> {
        val cacheKey = "irctc_dev:search:$originCode:$destCode:$travelDate"
        cache.getString(cacheKey)?.let { cachedJson ->
            runCatching {
                val arr = JSONArray(cachedJson)
                return jsonArrayToTrains(arr).let { list ->
                    if (env.irctcDevMaxTrainsPerPair > 0) list.take(env.irctcDevMaxTrainsPerPair) else list
                }
            }
        }

        val payload = getJson(
            "/api/v1/trains/search",
            mapOf("from" to originCode, "to" to destCode, "date" to travelDate.toString())
        )
        if (payload.opt("status") == false || payload.opt("success") == false) {
            val msg = (payload.optString("message") + " " + payload.optString("error")).lowercase()
            if (listOf("no train", "not found", "no direct", "empty").any { it in msg }) {
                cache.putString(cacheKey, "[]", SEARCH_TTL_SEC)
                return emptyList()
            }
            if (listOf("key", "unauthoriz", "credit", "limit").any { it in msg }) {
                error("irctc.dev error: ${payload.optString("message").ifEmpty { payload.optString("error") }}")
            }
            return emptyList()
        }

        val rawData = payload.opt("data")
        val rawTrains: JSONArray = when (rawData) {
            is JSONArray -> rawData
            is JSONObject -> rawData.optJSONArray("trains") ?: rawData.optJSONArray("data") ?: JSONArray()
            else -> payload.optJSONArray("trains") ?: JSONArray()
        }

        val normalized = mutableListOf<DiscoveredTrain>()
        var parseFailures = 0
        for (i in 0 until rawTrains.length()) {
            val item = rawTrains.optJSONObject(i) ?: continue
            val dayOffset = item.optInt("fromStationDayOffset", item.optInt("from_station_day_offset", 0)).coerceAtLeast(0)
            val runDays = item.opt("running_days") ?: item.opt("runningDays")
            if (!IrctcParsers.runsOnDate(runDays, travelDate, dayOffset)) continue

            val trainNo = listOf("trainNo", "train_number", "trainNumber", "train_no")
                .firstNotNullOfOrNull { k -> item.optString(k).trim().ifEmpty { null } } ?: run {
                parseFailures++
                continue
            }
            val trainName = item.optString("trainName").ifEmpty { item.optString("train_name") }.ifEmpty { "Train $trainNo" }.trim()
            val trainType = item.optString("trainType").ifEmpty { item.optString("type") }.ifEmpty { item.optString("train_type") }.ifEmpty { "Exp" }.trim()
            if ("UNRESERVED" in trainName.uppercase() || "UNRESERVED" in trainType.uppercase() || trainType.lowercase() in setOf("unreserved", "ur")) {
                continue
            }

            val fromCode = item.optString("fromStation").ifEmpty { item.optString("from_station") }.ifEmpty { item.optString("from") }.ifEmpty { originCode }.trim().uppercase()
            val toCode = item.optString("toStation").ifEmpty { item.optString("to_station") }.ifEmpty { item.optString("to") }.ifEmpty { destCode }.trim().uppercase()
            val dep = IrctcParsers.normalizeHhmm(item.optString("departure").ifEmpty { item.optString("departure_time") }.ifEmpty { item.optString("departureTime") })
            val arr = IrctcParsers.normalizeHhmm(item.optString("arrival").ifEmpty { item.optString("arrival_time") }.ifEmpty { item.optString("arrivalTime") })
            val durRaw = item.opt("durationMin") ?: item.opt("durationStr") ?: item.opt("travel_duration") ?: item.opt("duration") ?: item.opt("travelDuration")
            val durationMin = IrctcParsers.parseDurationMinutes(durRaw, dep, arr)

            val clsObj = item.opt("classes") ?: item.opt("classes_available") ?: item.opt("class_type")
            val clsList = mutableListOf<String>()
            when (clsObj) {
                is JSONArray -> for (j in 0 until clsObj.length()) {
                    clsObj.optString(j).trim().uppercase().takeIf { it.isNotEmpty() && it !in clsList }?.let { clsList.add(it) }
                }
                is String -> clsObj.split(Regex("[,|\\s]+")).forEach { raw ->
                    raw.trim().uppercase().takeIf { it.isNotEmpty() && it !in clsList }?.let { clsList.add(it) }
                }
            }
            val distRaw = item.opt("distance_km") ?: item.opt("distanceKm") ?: item.opt("distance")
            val distKm = IrctcParsers.parseDistanceKm(distRaw)

            normalized.add(
                DiscoveredTrain(
                    trainNo = trainNo,
                    trainName = trainName,
                    trainType = trainType,
                    fromCode = fromCode,
                    toCode = toCode,
                    depTime = dep,
                    arrTime = arr,
                    durationMinutes = durationMin,
                    distanceKm = distKm,
                    classes = clsList
                )
            )
        }

        normalized.sortWith(compareBy({ if ("SPECIAL" in it.trainType.uppercase() || it.trainType.uppercase() == "SPL") 1 else 0 }, { it.durationMinutes }))
        val capped = if (env.irctcDevMaxTrainsPerPair > 0) normalized.take(env.irctcDevMaxTrainsPerPair) else normalized

        if (capped.isNotEmpty() || parseFailures == 0) {
            cache.putString(cacheKey, trainsToJsonArray(capped).toString(), SEARCH_TTL_SEC)
        }
        return capped
    }

    private fun fetchSeatAvailability(
        trainNo: String,
        fromCode: String,
        toCode: String,
        travelDate: LocalDate,
        classCode: String
    ): AvailabilityStatus? {
        val targetIso = travelDate.toString()
        val cacheKey = "irctc_dev:avail:$trainNo:$fromCode:$toCode:$classCode:${env.irctcDevQuota}"
        val existingCal = cache.getString(cacheKey)?.let { runCatching { JSONObject(it) }.getOrNull() }
        if (existingCal != null && existingCal.has(targetIso)) {
            return IrctcParsers.parseAvailability(existingCal.optString(targetIso))
        }

        val safeTrainNo = URLEncoder.encode(trainNo.trim(), "UTF-8")
        val payload = try {
            getJson(
                "/api/v1/trains/$safeTrainNo/availability",
                mapOf(
                    "from" to fromCode,
                    "to" to toCode,
                    "date" to travelDate.format(DateTimeFormatter.ofPattern("dd-MM-yyyy")),
                    "class" to classCode,
                    "quota" to env.irctcDevQuota
                )
            )
        } catch (e: RateLimitSignal) {
            throw e
        } catch (e: RuntimeException) {
            val msg = (e.message ?: "").lowercase()
            if ("auth failed" in msg || "credits" in msg) throw e
            return null
        }

        if (payload.opt("success") == false || payload.opt("status") == false) return null
        val entries = payload.optJSONArray("availability")
            ?: payload.optJSONObject("data")?.optJSONArray("availability")
            ?: return null
        if (entries.length() == 0) return null

        val calObj = existingCal ?: JSONObject()
        var chosenRaw: String? = null
        var firstStatus: String? = null
        for (i in 0 until entries.length()) {
            val row = entries.optJSONObject(i) ?: continue
            val rawStatus = row.optString("status").ifEmpty { row.optString("current_status") }.trim()
            if (firstStatus == null && rawStatus.isNotEmpty()) firstStatus = rawStatus
            val iso = IrctcParsers.normalizeIsoDate(row.optString("date"))
            if (iso != null && rawStatus.isNotEmpty()) {
                calObj.put(iso, rawStatus)
                if (iso == targetIso) chosenRaw = rawStatus
            }
        }
        if (calObj.length() > 0) {
            cache.putString(cacheKey, calObj.toString(), AVAIL_TTL_SEC)
        }
        return IrctcParsers.parseAvailability(chosenRaw ?: firstStatus)
    }

    fun selectClasses(
        availableClasses: List<String>,
        overrideOrder: List<String>?,
        maxClasses: Int?,
        strictClasses: Boolean
    ): List<String> {
        val order = overrideOrder?.takeIf { it.isNotEmpty() } ?: env.irctcDevClasses
        val chosen = if (availableClasses.isEmpty()) {
            order
        } else {
            val matched = order.filter { it in availableClasses }
            if (matched.isNotEmpty() || strictClasses) matched else availableClasses
        }
        val limit = maxClasses ?: env.irctcDevMaxClassesPerTrain
        return if (limit > 0) chosen.take(limit) else chosen
    }

    fun fetchPrioritizedBatch(
        tasks: List<Triple<Pair<Hub, Hub>, DiscoveredTrain, Double?>>,
        travelDate: LocalDate,
        preferredClasses: List<String>,
        maxClasses: Int?,
        strictClasses: Boolean
    ): Triple<List<Triple<Hub, Hub, TransitLeg>>, Int, Int> {
        if (tasks.isEmpty()) return Triple(emptyList(), 0, 0)
        val capped = if (env.irctcDevMaxTrainsTotal > 0) tasks.take(env.irctcDevMaxTrainsTotal) else tasks
        val out = mutableListOf<Triple<Hub, Hub, TransitLeg>>()
        var deferred = 0
        var retryAfter = 0

        for ((idx, item) in capped.withIndex()) {
            val (pair, train, remBudget) = item
            val (oHub, dHub) = pair
            val classes = selectClasses(train.classes, preferredClasses, maxClasses, strictClasses)
            val built = mutableListOf<TransitLeg>()
            try {
                for (cls in classes) {
                    val fare = GeoUtils.estimateIrctcFare(cls, train.distanceKm, train.trainType)
                    if (remBudget != null && fare > remBudget) continue
                    val avail = fetchSeatAvailability(train.trainNo, train.fromCode, train.toCode, travelDate, cls)
                        ?: continue
                    built.add(
                        TransitLeg(
                            mode = TransportMode.RAIL,
                            operator = "Indian Railways",
                            serviceId = train.trainNo,
                            serviceName = train.trainName,
                            originHubCode = train.fromCode,
                            destinationCode = train.toCode,
                            departureTime = train.depTime,
                            arrivalTime = train.arrTime,
                            durationMinutes = train.durationMinutes,
                            costInr = fare,
                            availability = avail,
                            cabinOrClass = cls
                        )
                    )
                }
                built.forEach { out.add(Triple(oHub, dHub, it)) }
            } catch (sig: RateLimitSignal) {
                built.forEach { out.add(Triple(oHub, dHub, it)) }
                deferred = capped.size - idx
                retryAfter = sig.waitSeconds
                break
            }
        }
        return Triple(out, deferred, retryAfter)
    }

    private fun trainsToJsonArray(trains: List<DiscoveredTrain>): JSONArray {
        val arr = JSONArray()
        for (t in trains) {
            arr.put(JSONObject().apply {
                put("train_no", t.trainNo)
                put("train_name", t.trainName)
                put("train_type", t.trainType)
                put("from_code", t.fromCode)
                put("to_code", t.toCode)
                put("dep_time", t.depTime)
                put("arr_time", t.arrTime)
                put("duration_minutes", t.durationMinutes)
                put("distance_km", t.distanceKm)
                put("classes", JSONArray(t.classes))
            })
        }
        return arr
    }

    private fun jsonArrayToTrains(arr: JSONArray): List<DiscoveredTrain> {
        val list = mutableListOf<DiscoveredTrain>()
        for (i in 0 until arr.length()) {
            val o = arr.optJSONObject(i) ?: continue
            val cArr = o.optJSONArray("classes") ?: JSONArray()
            val classes = (0 until cArr.length()).map { cArr.optString(it) }.filter { it.isNotEmpty() }
            list.add(
                DiscoveredTrain(
                    trainNo = o.optString("train_no"),
                    trainName = o.optString("train_name"),
                    trainType = o.optString("train_type", "Exp"),
                    fromCode = o.optString("from_code"),
                    toCode = o.optString("to_code"),
                    depTime = o.optString("dep_time"),
                    arrTime = o.optString("arr_time"),
                    durationMinutes = o.optInt("duration_minutes", 480),
                    distanceKm = o.optInt("distance_km", 500),
                    classes = classes
                )
            )
        }
        return list
    }
}

class IgnavFlightClient(
    private val env: EnvConfig,
    private val cache: ApiDiskCache
) {
    fun apiReady(): Boolean = env.ignavApiKey.isNotEmpty()

    fun searchFlights(
        originHub: Hub,
        destHub: Hub,
        travelDate: LocalDate,
        maxOffers: Int = 5
    ): List<TransitLeg> {
        if (originHub.mode != TransportMode.FLIGHT || destHub.mode != TransportMode.FLIGHT || originHub.code == destHub.code) {
            return emptyList()
        }
        if (GeoUtils.haversineKm(Pair(originHub.latitude, originHub.longitude), Pair(destHub.latitude, destHub.longitude)) < 180.0) {
            return emptyList()
        }
        check(apiReady()) { "IGNAV_API_KEY missing in bundled .env." }
        check(SecurityUtils.isSafeApiUrl(env.ignavBaseUrl)) { "Unsafe IGNAV_BASE_URL scheme." }

        val cacheKey = "ignav:flights:${originHub.code}:${destHub.code}:$travelDate:$maxOffers"
        cache.getString(cacheKey)?.let { cachedJson ->
            runCatching { return jsonArrayToLegs(JSONArray(cachedJson)) }
        }

        val reqBody = JSONObject().apply {
            put("origin", originHub.code)
            put("destination", destHub.code)
            put("departure_date", travelDate.toString())
        }.toString()

        val conn = (URL("${env.ignavBaseUrl}/fares/one-way").openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"
            connectTimeout = 20_000
            readTimeout = 20_000
            doOutput = true
            setRequestProperty("X-Api-Key", env.ignavApiKey)
            setRequestProperty("Content-Type", "application/json")
            setRequestProperty("Accept", "application/json")
        }
        val payload = try {
            conn.outputStream.use { it.write(reqBody.toByteArray(StandardCharsets.UTF_8)) }
            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val body = SecurityUtils.readBounded(stream)
            if (code == 401 || code == 403) error("Ignav auth failed (HTTP $code).")
            if (code == 402 || code == 429) error("Ignav quota / rate limit reached (HTTP $code).")
            if (code !in 200..299) error("Ignav HTTP $code: ${conn.responseMessage}")
            JSONObject(body)
        } finally {
            conn.disconnect()
        }

        val rawItins = payload.optJSONArray("itineraries") ?: JSONArray()
        val out = mutableListOf<TransitLeg>()
        for (i in 0 until rawItins.length()) {
            val itin = rawItins.optJSONObject(i) ?: continue
            val priceObj = itin.optJSONObject("price") ?: continue
            val amount = priceObj.optDouble("amount", 0.0)
            if (amount <= 0.0) continue
            val currency = priceObj.optString("currency", "INR").trim().uppercase()
            val costInr = when (currency) {
                "INR" -> amount
                "USD" -> amount * 85.0
                else -> amount
            }

            val outbound = itin.optJSONObject("outbound") ?: continue
            val segments = outbound.optJSONArray("segments") ?: continue
            if (segments.length() == 0) continue

            val firstSeg = segments.optJSONObject(0) ?: continue
            val lastSeg = segments.optJSONObject(segments.length() - 1) ?: continue
            val operatorName = outbound.optString("carrier")
                .ifEmpty { firstSeg.optString("operating_carrier_name") }
                .ifEmpty { firstSeg.optString("marketing_carrier_code") }
                .ifEmpty { "Airline" }.trim()
            val flightNums = (0 until segments.length()).mapNotNull { idx ->
                val seg = segments.optJSONObject(idx) ?: return@mapNotNull null
                val cc = seg.optString("marketing_carrier_code").trim()
                val fn = seg.optString("flight_number").trim()
                listOf(cc, fn).filter { it.isNotEmpty() }.joinToString("-").ifEmpty { null }
            }.joinToString("/").ifEmpty { operatorName }
            val stopsLabel = if (segments.length() == 1) "Non-Stop" else "${segments.length() - 1}-Stop"
            val dep = IrctcParsers.normalizeHhmm(firstSeg.optString("departure_time_local").ifEmpty { firstSeg.optString("departure_time_utc") })
            val arr = IrctcParsers.normalizeHhmm(lastSeg.optString("arrival_time_local").ifEmpty { lastSeg.optString("arrival_time_utc") })
            val dur = outbound.optInt("duration_minutes", 90).coerceAtLeast(1)
            val cabin = itin.optString("cabin_class", "Economy").trim().replaceFirstChar { it.uppercase() }

            out.add(
                TransitLeg(
                    mode = TransportMode.FLIGHT,
                    operator = operatorName,
                    serviceId = flightNums,
                    serviceName = "$operatorName $stopsLabel",
                    originHubCode = originHub.code,
                    destinationCode = destHub.code,
                    departureTime = dep,
                    arrivalTime = arr,
                    durationMinutes = dur,
                    costInr = (costInr * 100.0).roundToInt() / 100.0,
                    availability = AvailabilityStatus.available(9),
                    cabinOrClass = cabin
                )
            )
        }

        val top = out.sortedWith(compareBy({ it.costInr }, { it.durationMinutes })).take(maxOffers)
        cache.putString(cacheKey, legsToJsonArray(top).toString(), env.ignavFlightCacheHours * 3600.0)
        return top
    }

    private fun legsToJsonArray(legs: List<TransitLeg>): JSONArray {
        val arr = JSONArray()
        for (l in legs) {
            arr.put(JSONObject().apply {
                put("operator", l.operator)
                put("service_id", l.serviceId)
                put("service_name", l.serviceName)
                put("origin_hub_code", l.originHubCode)
                put("destination_code", l.destinationCode)
                put("departure_time", l.departureTime)
                put("arrival_time", l.arrivalTime)
                put("duration_minutes", l.durationMinutes)
                put("cost_inr", l.costInr)
                put("cabin_or_class", l.cabinOrClass)
            })
        }
        return arr
    }

    private fun jsonArrayToLegs(arr: JSONArray): List<TransitLeg> {
        val list = mutableListOf<TransitLeg>()
        for (i in 0 until arr.length()) {
            val o = arr.optJSONObject(i) ?: continue
            list.add(
                TransitLeg(
                    mode = TransportMode.FLIGHT,
                    operator = o.optString("operator"),
                    serviceId = o.optString("service_id"),
                    serviceName = o.optString("service_name"),
                    originHubCode = o.optString("origin_hub_code"),
                    destinationCode = o.optString("destination_code"),
                    departureTime = o.optString("departure_time"),
                    arrivalTime = o.optString("arrival_time"),
                    durationMinutes = o.optInt("duration_minutes", 90),
                    costInr = o.optDouble("cost_inr", 0.0),
                    availability = AvailabilityStatus.available(9),
                    cabinOrClass = o.optString("cabin_or_class", "Economy")
                )
            )
        }
        return list
    }
}

class BackendApiClient(
    private val env: EnvConfig,
    private val context: Context? = null
) {
    companion object {
        private const val PREFS_NAME = "journey_optimizer_prefs"
        private const val KEY_LAST_CALL_MS = "last_backend_call_ms"
        private const val KEY_CUSTOM_TOKEN = "custom_app_token"
        private const val WAKE_COOLDOWN_MS = 15L * 60L * 1000L
        private const val MAX_HTTP_500_ATTEMPTS = 3
        private val RETRY_BACKOFF_MS = longArrayOf(2000L, 4000L)
    }

    fun isConfigured(): Boolean = env.backendUrl.isNotEmpty() && SecurityUtils.isSafeApiUrl(env.backendUrl)

    fun getEffectiveToken(): String {
        val prefs = context?.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val saved = prefs?.getString(KEY_CUSTOM_TOKEN, "")?.trim().orEmpty()
        return saved.ifEmpty { env.appClientToken }
    }

    fun setCustomToken(token: String) {
        val prefs = context?.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE) ?: return
        prefs.edit().putString(KEY_CUSTOM_TOKEN, token.trim()).apply()
    }

    private fun openAuthedGet(urlStr: String, timeoutMs: Int = 8_000): JSONObject? {
        if (!isConfigured()) return null
        val conn = (URL(urlStr).openConnection() as HttpURLConnection).apply {
            requestMethod = "GET"
            connectTimeout = timeoutMs
            readTimeout = timeoutMs
            setRequestProperty("Accept", "application/json")
            val tok = getEffectiveToken()
            if (tok.isNotEmpty()) setRequestProperty("X-App-Token", tok)
        }
        return try {
            val code = conn.responseCode
            if (code !in 200..299) return null
            val body = SecurityUtils.readBounded(conn.inputStream)
            JSONObject(body)
        } catch (_: Exception) {
            null
        } finally {
            conn.disconnect()
        }
    }

    fun searchStations(
        query: String,
        limit: Int = 15,
        includePlaces: Boolean = true,
        remote: String = "auto"
    ): List<CitySearchItem>? {
        if (!isConfigured()) return null
        val encQ = URLEncoder.encode(query.trim(), "UTF-8")
        val obj = openAuthedGet(
            "${env.backendUrl}/api/stations/search?q=$encQ&limit=$limit&include_places=$includePlaces&remote=$remote"
        ) ?: return null
        val arr = obj.optJSONArray("results") ?: return emptyList()
        return (0 until arr.length()).mapNotNull { i ->
            val o = arr.optJSONObject(i) ?: return@mapNotNull null
            val aliasesArr = o.optJSONArray("aliases") ?: JSONArray()
            val aliases = (0 until aliasesArr.length()).mapNotNull { j ->
                aliasesArr.optString(j).takeIf { it.isNotEmpty() }
            }
            CitySearchItem(
                name = o.optString("name"),
                state = o.optString("state"),
                latitude = o.optDouble("latitude", 0.0),
                longitude = o.optDouble("longitude", 0.0),
                source = o.optString("source", "station"),
                code = if (o.isNull("code")) null else o.optString("code").takeIf { it.isNotEmpty() },
                trainCount = o.optInt("train_count", 0),
                aliases = aliases
            )
        }
    }

    fun searchCities(query: String, limit: Int = 10, remote: String = "auto"): List<CitySearchItem>? =
        searchStations(query = query, limit = limit, includePlaces = true, remote = remote)

    fun fetchCaptchaChallenge(): CaptchaChallenge {
        check(isConfigured()) { "Backend server is not configured." }
        val conn = (URL("${env.backendUrl}/api/captcha/new").openConnection() as HttpURLConnection).apply {
            requestMethod = "GET"
            connectTimeout = 10_000
            readTimeout = 10_000
            setRequestProperty("Accept", "application/json")
            val tok = getEffectiveToken()
            if (tok.isNotEmpty()) setRequestProperty("X-App-Token", tok)
        }
        return try {
            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val body = SecurityUtils.readBounded(stream, maxBytes = 512_000)
            if (code !in 200..299) {
                val detail = runCatching { JSONObject(body).optString("detail") }.getOrDefault("")
                error(SecurityUtils.redactSecrets(detail.ifEmpty { "Failed to load CAPTCHA (HTTP $code)." }, env))
            }
            val obj = JSONObject(body)
            CaptchaChallenge(
                captchaId = obj.getString("captcha_id"),
                imageBase64 = obj.getString("image_base64"),
                expiresInSeconds = obj.optInt("expires_in_seconds", 300),
                length = obj.optInt("length", 6),
                isLocal = false
            )
        } finally {
            conn.disconnect()
        }
    }

    fun verifyCaptchaChallenge(captchaId: String, answer: String): CaptchaVerifyResult {
        check(isConfigured()) { "Backend server is not configured." }
        val reqBody = JSONObject().apply {
            put("captcha_id", captchaId)
            put("captcha_answer", answer.trim().uppercase())
        }.toString().toByteArray(StandardCharsets.UTF_8)
        val conn = (URL("${env.backendUrl}/api/captcha/verify").openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"
            doOutput = true
            connectTimeout = 10_000
            readTimeout = 10_000
            setRequestProperty("Content-Type", "application/json")
            setRequestProperty("Accept", "application/json")
            val tok = getEffectiveToken()
            if (tok.isNotEmpty()) setRequestProperty("X-App-Token", tok)
        }
        return try {
            conn.outputStream.use { it.write(reqBody) }
            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val body = SecurityUtils.readBounded(stream, maxBytes = 128_000)
            val obj = runCatching { JSONObject(body) }.getOrNull()
            if (code !in 200..299 || obj?.optBoolean("verified", false) != true) {
                val detail = obj?.optString("detail")?.ifEmpty { null }
                    ?: "CAPTCHA verification failed (HTTP $code)."
                throw CaptchaRequiredSignal(SecurityUtils.redactSecrets(detail, env))
            }
            CaptchaVerifyResult(
                captchaToken = obj.getString("captcha_token"),
                usesRemaining = obj.optInt("uses_remaining", 5),
                expiresInSeconds = obj.optInt("expires_in_seconds", 600)
            )
        } finally {
            conn.disconnect()
        }
    }

    fun fetchNearbyHubs(
        origin: String,
        dest: String,
        originRadiusKm: Double,
        destRadiusKm: Double,
        originCode: String = "",
        destCode: String = ""
    ): NearbyHubsPreview? {
        if (!isConfigured()) return null
        val encO = URLEncoder.encode(origin.trim(), "UTF-8")
        val encD = URLEncoder.encode(dest.trim(), "UTF-8")
        val encOc = URLEncoder.encode(originCode.trim().uppercase(), "UTF-8")
        val encDc = URLEncoder.encode(destCode.trim().uppercase(), "UTF-8")
        val obj = openAuthedGet(
            "${env.backendUrl}/api/hubs/nearby?origin=$encO&dest=$encD&origin_code=$encOc&dest_code=$encDc&origin_radius_km=$originRadiusKm&dest_radius_km=$destRadiusKm"
        ) ?: return null
        return NearbyHubsPreview(
            origin = if (obj.isNull("origin")) null else obj.optJSONObject("origin")?.let { parseCity(it) },
            dest = if (obj.isNull("dest")) null else obj.optJSONObject("dest")?.let { parseCity(it) },
            corridorKm = if (obj.isNull("corridor_km")) null else obj.optDouble("corridor_km"),
            includedOriginHubs = parseHubList(obj.optJSONArray("included_origin_hubs")),
            excludedOriginHubs = parseHubList(obj.optJSONArray("excluded_origin_hubs")),
            includedDestHubs = parseHubList(obj.optJSONArray("included_dest_hubs")),
            excludedDestHubs = parseHubList(obj.optJSONArray("excluded_dest_hubs"))
        )
    }

    private fun lastCallMs(): Long {
        val prefs = context?.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE) ?: return 0L
        return prefs.getLong(KEY_LAST_CALL_MS, 0L)
    }

    private fun recordCallNow() {
        val prefs = context?.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE) ?: return
        prefs.edit().putLong(KEY_LAST_CALL_MS, System.currentTimeMillis()).apply()
    }

    fun shouldWakeBackend(): Boolean {
        val last = lastCallMs()
        if (last <= 0L) return true
        return (System.currentTimeMillis() - last) >= WAKE_COOLDOWN_MS
    }

    private fun isRetryableResponse(code: Int, body: String): Boolean {
        if (code == 500 || code == 503 || code == 504) return true
        if (code == 502) {
            val detail = runCatching { JSONObject(body).optString("detail") }.getOrDefault("").lowercase()
            val permanentMarkers = listOf(
                "authentication failed",
                "invalid api key",
                "not configured",
                "credit",
                "http 401",
                "http 402",
                "http 403"
            )
            return permanentMarkers.none { it in detail }
        }
        return false
    }

    /**
     * POST JSON payload to /api/optimize, retrying up to 2 more times (3 total attempts) on:
     * - transient backend/proxy errors (HTTP 500, 503, 504, and non-auth/non-credit 502)
     * - transient DNS / connection / timeout errors (e.g. UnknownHostException on mobile radio wake)
     */
    private fun postOptimizeWith500Retry(
        payload: JSONObject,
        captchaToken: String? = null,
        onRetry: ((nextAttempt: Int, totalAttempts: Int) -> Unit)? = null
    ): Triple<Int, String, Pair<String, Int?>> {
        val bodyBytes = payload.toString().toByteArray(StandardCharsets.UTF_8)
        var lastCode = 500
        var lastBody = ""
        var lastMsg = "Internal Server Error"
        var lastUsesLeft: Int? = null
        var lastIoError: java.io.IOException? = null
        for (attempt in 0 until MAX_HTTP_500_ATTEMPTS) {
            var conn: HttpURLConnection? = null
            try {
                conn = (URL("${env.backendUrl}/api/optimize").openConnection() as HttpURLConnection).apply {
                    requestMethod = "POST"
                    doOutput = true
                    connectTimeout = 15_000
                    readTimeout = 60_000
                    setRequestProperty("Content-Type", "application/json")
                    setRequestProperty("Accept", "application/json")
                    val tok = getEffectiveToken()
                    if (tok.isNotEmpty()) {
                        setRequestProperty("X-App-Token", tok)
                    }
                    if (!captchaToken.isNullOrBlank()) {
                        setRequestProperty("X-Captcha-Token", captchaToken.trim())
                    }
                }
                conn.outputStream.use { os -> os.write(bodyBytes) }
                val code = conn.responseCode
                val stream = if (code in 200..299) conn.inputStream else conn.errorStream
                val text = SecurityUtils.readBounded(stream)
                val msg = conn.responseMessage.orEmpty()
                val usesLeft = conn.getHeaderField("X-Captcha-Uses-Remaining")?.trim()?.toIntOrNull()
                val captchaReqHeader = conn.getHeaderField("X-Captcha-Required")?.trim()?.equals("true", ignoreCase = true) == true
                lastCode = code
                lastBody = text
                lastMsg = msg
                lastUsesLeft = usesLeft
                lastIoError = null
                if (code == 403 && (captchaReqHeader || text.contains("captcha", ignoreCase = true))) {
                    val detail = runCatching { JSONObject(text).optString("detail") }.getOrDefault("")
                    throw CaptchaRequiredSignal(
                        SecurityUtils.redactSecrets(detail.ifEmpty { "Please complete CAPTCHA verification." }, env)
                    )
                }
                if (!isRetryableResponse(code, text) || attempt == MAX_HTTP_500_ATTEMPTS - 1) {
                    return Triple(code, text, msg to usesLeft)
                }
            } catch (sig: CaptchaRequiredSignal) {
                throw sig
            } catch (e: java.io.IOException) {
                lastIoError = e
                if (attempt == MAX_HTTP_500_ATTEMPTS - 1) {
                    throw e
                }
            } finally {
                conn?.disconnect()
            }
            onRetry?.invoke(attempt + 2, MAX_HTTP_500_ATTEMPTS)
            val delayMs = RETRY_BACKOFF_MS.getOrElse(attempt) { 4000L }
            if (delayMs > 0L) {
                Thread.sleep(delayMs)
            }
        }
        lastIoError?.let { throw it }
        return Triple(lastCode, lastBody, lastMsg to lastUsesLeft)
    }

    /**
     * Silently warm up the backend via GET /api/meta (avoids triggering CAPTCHA or API credits).
     */
    fun wakeIfNeeded(): Boolean {
        if (!isConfigured() || !shouldWakeBackend()) return false
        return try {
            val obj = openAuthedGet("${env.backendUrl}/api/meta", timeoutMs = 15_000)
            if (obj != null) {
                recordCallNow()
                true
            } else {
                false
            }
        } catch (_: Exception) {
            false
        }
    }

    fun optimize(
        originCityName: String,
        destCityName: String,
        travelDate: LocalDate,
        originRadiusKm: Double,
        destRadiusKm: Double,
        preference: PreferenceMode,
        modeFilter: TransportMode?,
        classChoice: String,
        maxBudgetInr: Double?,
        maxRailPairs: Int,
        maxTrainsTotal: Int,
        useMock: Boolean,
        timeWindow: TimeWindowConfig = TimeWindowConfig(),
        originStationCode: String? = null,
        destStationCode: String? = null,
        preferredClassesOverride: List<String>? = null,
        strictClassesOverride: Boolean? = null,
        captchaToken: String? = null,
        onCaptchaUsesRemaining: ((Int) -> Unit)? = null,
        onRetry: ((nextAttempt: Int, totalAttempts: Int) -> Unit)? = null
    ): OptimizationResult {
        val (parsedClasses, parsedMax, parsedStrict) = OptimizerEngine.parseClassChoice(classChoice)
        val prefClasses = preferredClassesOverride?.takeIf { it.isNotEmpty() } ?: parsedClasses
        val maxClasses = if (preferredClassesOverride != null) null else parsedMax
        val strictClasses = strictClassesOverride ?: parsedStrict
        val payload = JSONObject().apply {
            put("origin_city", originCityName)
            put("destination_city", destCityName)
            if (!originStationCode.isNullOrBlank()) put("origin_station_code", originStationCode.trim().uppercase())
            else put("origin_station_code", JSONObject.NULL)
            if (!destStationCode.isNullOrBlank()) put("destination_station_code", destStationCode.trim().uppercase())
            else put("destination_station_code", JSONObject.NULL)
            put("travel_date", travelDate.toString())
            put("origin_radius_km", originRadiusKm)
            put("dest_radius_km", destRadiusKm)
            put("preference", preference.name.lowercase())
            if (modeFilter != null) {
                put("mode_filter", modeFilter.name.lowercase())
            } else {
                put("mode_filter", JSONObject.NULL)
            }
            if (maxBudgetInr != null) {
                put("max_budget_inr", maxBudgetInr)
            } else {
                put("max_budget_inr", JSONObject.NULL)
            }
            if (prefClasses != null) {
                put("preferred_classes", JSONArray(prefClasses))
            } else {
                put("preferred_classes", JSONObject.NULL)
            }
            if (maxClasses != null) {
                put("max_classes_per_train", maxClasses)
            } else {
                put("max_classes_per_train", JSONObject.NULL)
            }
            put("strict_classes", strictClasses)
            put("depart_after", timeWindow.departAfter.trim().ifEmpty { JSONObject.NULL })
            put("depart_before", timeWindow.departBefore.trim().ifEmpty { JSONObject.NULL })
            put("arrive_after", timeWindow.arriveAfter.trim().ifEmpty { JSONObject.NULL })
            put("arrive_before", timeWindow.arriveBefore.trim().ifEmpty { JSONObject.NULL })
            put("prefer_overnight", timeWindow.preferOvernight)
            put("time_filter_strict", timeWindow.strict)
            put("max_rail_pairs", maxRailPairs)
            put("max_trains_total", maxTrainsTotal)
            put("use_mock", useMock)
        }

        val (code, body, metaPair) = postOptimizeWith500Retry(
            payload,
            captchaToken = captchaToken,
            onRetry = onRetry
        )
        val (msg, usesLeft) = metaPair
        if (usesLeft != null) onCaptchaUsesRemaining?.invoke(usesLeft)
        if (code < 500) {
            recordCallNow()
        }
        if (code !in 200..299) {
            val detail = runCatching { JSONObject(body).optString("detail") }.getOrDefault("")
            error(SecurityUtils.redactSecrets("Backend HTTP $code: ${detail.ifEmpty { msg }}", env))
        }
        return parseOptimizationResult(JSONObject(body))
    }

    private fun parseOptimizationResult(obj: JSONObject): OptimizationResult {
        val routesArr = obj.optJSONArray("routes") ?: JSONArray()
        val routes = (0 until routesArr.length()).mapNotNull { i ->
            routesArr.optJSONObject(i)?.let { parseRouteOption(it) }
        }
        val warningsArr = obj.optJSONArray("warnings") ?: JSONArray()
        val warnings = (0 until warningsArr.length()).mapNotNull { i ->
            warningsArr.optString(i).takeIf { it.isNotEmpty() }
        }
        val bookingObj = if (obj.isNull("booking_info")) null else obj.optJSONObject("booking_info")
        val bookingInfo = bookingObj?.let { b ->
            BookingWindowInfo(
                travelDate = b.optString("travel_date"),
                arpOpenDate = b.optString("arp_open_date"),
                arpOpenIst = b.optString("arp_open_ist"),
                arpIsOpen = b.optBoolean("arp_is_open", true),
                arpDaysUntilOpen = b.optInt("arp_days_until_open", 0),
                tatkalDate = b.optString("tatkal_date"),
                tatkalAcOpenIst = b.optString("tatkal_ac_open_ist"),
                tatkalNonAcOpenIst = b.optString("tatkal_non_ac_open_ist"),
                leg2TatkalDate = if (b.isNull("leg2_tatkal_date")) null else b.optString("leg2_tatkal_date").takeIf { it.isNotEmpty() },
                leg2TatkalAcOpenIst = if (b.isNull("leg2_tatkal_ac_open_ist")) null else b.optString("leg2_tatkal_ac_open_ist").takeIf { it.isNotEmpty() },
                leg2TatkalNonAcOpenIst = if (b.isNull("leg2_tatkal_non_ac_open_ist")) null else b.optString("leg2_tatkal_non_ac_open_ist").takeIf { it.isNotEmpty() }
            )
        }
        return OptimizationResult(
            originCity = parseCity(obj.getJSONObject("origin_city")),
            destCity = parseCity(obj.getJSONObject("destination_city")),
            routes = routes,
            includedOriginHubs = parseHubList(obj.optJSONArray("included_origin_hubs")),
            excludedOriginHubs = parseHubList(obj.optJSONArray("excluded_origin_hubs")),
            includedDestHubs = parseHubList(obj.optJSONArray("included_dest_hubs")),
            excludedDestHubs = parseHubList(obj.optJSONArray("excluded_dest_hubs")),
            daysAhead = obj.optInt("days_ahead", 0),
            deferredRailChecks = obj.optInt("deferred_rail_checks", 0),
            retryAfterSeconds = obj.optInt("retry_after_seconds", 0),
            bookingInfo = bookingInfo,
            warnings = warnings
        )
    }

    private fun parseCity(o: JSONObject): CityLocation {
        val aliasesArr = o.optJSONArray("aliases") ?: JSONArray()
        val aliases = (0 until aliasesArr.length()).mapNotNull { i ->
            aliasesArr.optString(i).takeIf { it.isNotEmpty() }
        }
        return CityLocation(
            name = o.optString("name"),
            state = o.optString("state"),
            latitude = o.optDouble("latitude", 0.0),
            longitude = o.optDouble("longitude", 0.0),
            aliases = aliases
        )
    }

    private fun parseHub(o: JSONObject): Hub {
        val mode = if (o.optString("mode") == "flight") TransportMode.FLIGHT else TransportMode.RAIL
        return Hub(
            code = o.optString("code"),
            name = o.optString("name"),
            city = o.optString("city"),
            state = o.optString("state"),
            mode = mode,
            tier = o.optString("tier", "major"),
            latitude = o.optDouble("latitude", 0.0),
            longitude = o.optDouble("longitude", 0.0),
            distanceFromOriginKm = if (o.isNull("distance_from_origin_km")) null else o.optDouble("distance_from_origin_km"),
            distanceFromDestKm = if (o.isNull("distance_from_destination_km")) null else o.optDouble("distance_from_destination_km")
        )
    }

    private fun parseHubList(arr: JSONArray?): List<Hub> {
        if (arr == null) return emptyList()
        return (0 until arr.length()).mapNotNull { i -> arr.optJSONObject(i)?.let { parseHub(it) } }
    }

    private fun parseTransfer(o: JSONObject): LocalTransferLeg = LocalTransferLeg(
        hubCode = o.optString("hub_code"),
        direction = o.optString("direction", "first_mile"),
        label = o.optString("label"),
        roadDistanceKm = o.optDouble("road_distance_km", 0.0),
        durationMinutes = o.optInt("duration_minutes", 0),
        costInr = o.optDouble("cost_inr", 0.0)
    )

    private fun parseAvailability(o: JSONObject): AvailabilityStatus {
        val kind = runCatching { AvailabilityType.valueOf(o.optString("status_type", "AVL").uppercase()) }
            .getOrDefault(AvailabilityType.AVL)
        return AvailabilityStatus(
            statusType = kind,
            availableSeats = o.optInt("available_seats", 0),
            waitlistNumber = o.optInt("waitlist_number", 0),
            rawLabel = o.optString("raw_label", kind.name)
        )
    }

    private fun parseTransitLeg(o: JSONObject): TransitLeg {
        val mode = if (o.optString("mode") == "flight") TransportMode.FLIGHT else TransportMode.RAIL
        return TransitLeg(
            mode = mode,
            operator = o.optString("operator"),
            serviceId = o.optString("service_id"),
            serviceName = o.optString("service_name"),
            originHubCode = o.optString("origin_hub_code"),
            destinationCode = o.optString("destination_code"),
            departureTime = o.optString("departure_time"),
            arrivalTime = o.optString("arrival_time"),
            durationMinutes = o.optInt("duration_minutes", 0),
            costInr = o.optDouble("cost_inr", 0.0),
            availability = parseAvailability(o.getJSONObject("availability")),
            cabinOrClass = o.optString("cabin_or_class")
        )
    }

    private fun parseRouteOption(o: JSONObject): RouteOption {
        val warnArr = o.optJSONArray("delay_warnings") ?: JSONArray()
        val delayWarnings = (0 until warnArr.length()).mapNotNull { i ->
            warnArr.optString(i).takeIf { it.isNotEmpty() }
        }
        return RouteOption(
            originHub = parseHub(o.getJSONObject("origin_hub")),
            destHub = parseHub(o.getJSONObject("dest_hub")),
            firstMileLeg = parseTransfer(o.getJSONObject("first_mile_leg")),
            transitLeg = parseTransitLeg(o.getJSONObject("transit_leg")),
            lastMileLeg = parseTransfer(o.getJSONObject("last_mile_leg")),
            transferHub = if (o.isNull("transfer_hub")) null else o.optJSONObject("transfer_hub")?.let { parseHub(it) },
            connectingLeg = if (o.isNull("connecting_leg")) null else o.optJSONObject("connecting_leg")?.let { parseTransitLeg(it) },
            transferBufferMinutes = o.optInt("transfer_buffer_minutes", 0),
            bufferMinutes = o.optInt("buffer_minutes", 20),
            recommendedBufferMinutes = o.optInt("recommended_buffer_minutes", o.optInt("buffer_minutes", 20)),
            leaveHomeTime = o.optString("leave_home_time", ""),
            reachHubByTime = o.optString("reach_hub_by_time", ""),
            finalArrivalTime = o.optString("final_arrival_time", ""),
            timeWindowMatch = o.optBoolean("time_window_match", true),
            timeWindowPenalty = o.optDouble("time_window_penalty", 0.0),
            delayRiskLevel = o.optString("delay_risk_level", "low"),
            delayWarnings = delayWarnings,
            totalCostInr = o.optDouble("total_cost_inr", 0.0),
            totalDurationMinutes = o.optInt("total_duration_minutes", 0),
            waitlistPenalty = o.optDouble("waitlist_penalty", 0.0),
            score = o.optDouble("score", 0.0),
            rank = o.optInt("rank", 0)
        )
    }
}
