package com.journeyoptimizer.app

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.provider.CalendarContract
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.scale
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.PopupProperties
import kotlinx.coroutines.*
import org.json.JSONArray
import org.json.JSONObject
import java.net.URLEncoder
import java.time.Instant
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.ZoneId
import java.time.ZoneOffset
import java.time.temporal.ChronoUnit

// Modern Indian Transit Atlas palette — matched 1:1 with web/styles.css
private val AppDarkColors = darkColorScheme(
    primary = Color(0xFF14B8A6),
    onPrimary = Color(0xFF04211E),
    background = Color(0xFF09100F),
    surface = Color(0xFF101917),
    surfaceVariant = Color(0xFF162320),
    onBackground = Color(0xFFEEF6F3),
    onSurface = Color(0xFFEEF6F3),
    onSurfaceVariant = Color(0xFF8DA69E),
    outline = Color(0xFF213430),
    secondaryContainer = Color(0xFF0D3D33),
    onSecondaryContainer = Color(0xFF99F6E4)
)

private val AppLightColors = lightColorScheme(
    primary = Color(0xFF0F766E),
    onPrimary = Color(0xFFFFFFFF),
    background = Color(0xFFF4F6F3),
    surface = Color(0xFFFFFFFF),
    surfaceVariant = Color(0xFFEAF0EB),
    onBackground = Color(0xFF0F2019),
    onSurface = Color(0xFF0F2019),
    onSurfaceVariant = Color(0xFF566B61),
    outline = Color(0xFFD8E1DA),
    secondaryContainer = Color(0xFFE6F5F3),
    onSecondaryContainer = Color(0xFF0D5F59)
)

private data class AtlasPalette(
    val isDark: Boolean,
    val bg: Color,
    val elevated: Color,
    val subtle: Color,
    val border: Color,
    val text: Color,
    val muted: Color,
    val accent: Color,
    val accentSoft: Color,
    val accentFg: Color,
    val rail: Color,
    val flight: Color,
    val bus: Color,
    val transfer: Color,
    val origin: Color,
    val dest: Color,
    val avlBg: Color,
    val avlFg: Color,
    val racBg: Color,
    val racFg: Color,
    val wlBg: Color,
    val wlFg: Color,
    val regBg: Color,
    val regFg: Color
)

private fun atlasPalette(dark: Boolean) = if (dark) {
    AtlasPalette(
        isDark = true,
        bg = Color(0xFF09100F),
        elevated = Color(0xFF101917),
        subtle = Color(0xFF162320),
        border = Color(0xFF213430),
        text = Color(0xFFEEF6F3),
        muted = Color(0xFF8DA69E),
        accent = Color(0xFF14B8A6),
        accentSoft = Color(0x2414B8A6),
        accentFg = Color(0xFF04211E),
        rail = Color(0xFF2DD4BF),
        flight = Color(0xFF60A5FA),
        bus = Color(0xFFFBBF24),
        transfer = Color(0xFFC084FC),
        origin = Color(0xFF34D399),
        dest = Color(0xFFFB7185),
        avlBg = Color(0xFF0B3129),
        avlFg = Color(0xFF6EE7B7),
        racBg = Color(0xFF3B2408),
        racFg = Color(0xFFFCD34D),
        wlBg = Color(0xFF3D1F0D),
        wlFg = Color(0xFFFDBA74),
        regBg = Color(0xFF3C1414),
        regFg = Color(0xFFFCA5A5)
    )
} else {
    AtlasPalette(
        isDark = false,
        bg = Color(0xFFF4F6F3),
        elevated = Color(0xFFFFFFFF),
        subtle = Color(0xFFEAF0EB),
        border = Color(0xFFD8E1DA),
        text = Color(0xFF0F2019),
        muted = Color(0xFF566B61),
        accent = Color(0xFF0F766E),
        accentSoft = Color(0xFFE6F5F3),
        accentFg = Color(0xFFFFFFFF),
        rail = Color(0xFF0D9488),
        flight = Color(0xFF2563EB),
        bus = Color(0xFFD97706),
        transfer = Color(0xFF7C3AED),
        origin = Color(0xFF16A34A),
        dest = Color(0xFFE11D48),
        avlBg = Color(0xFFDCFCE7),
        avlFg = Color(0xFF166534),
        racBg = Color(0xFFFEF3C7),
        racFg = Color(0xFF92400E),
        wlBg = Color(0xFFFFEDD5),
        wlFg = Color(0xFF9A3412),
        regBg = Color(0xFFFEE2E2),
        regFg = Color(0xFF991B1B)
    )
}

private data class PopularCorridor(
    val from: String,
    val fromCode: String,
    val to: String,
    val toCode: String,
    val note: String
)

private val POPULAR_CORRIDORS = listOf(
    PopularCorridor("Rupnagar", "RPAR", "Lucknow", "LKO", "Punjab → UP · Nearby hubs"),
    PopularCorridor("New Delhi", "NDLS", "Varanasi Jn", "BSB", "Rail + Air corridor"),
    PopularCorridor("Mumbai CSMT", "CSMT", "Pune Jn", "PUNE", "Intercity express rail"),
    PopularCorridor("Kanpur Central", "CNB", "Kota Jn", "KOTA", "Direct + 2-leg hub test"),
    PopularCorridor("KSR Bengaluru", "SBC", "Ernakulam Jn", "ERS", "South India rail + air"),
    PopularCorridor("Darbhanga Jn", "DBG", "Ujjain Jn", "UJN", "Direct from railways.db")
)

private val CLASS_PRESETS = mapOf(
    "SL+3A" to listOf("SL", "3A"),
    "AC Only" to listOf("3E", "3A", "2A", "1A"),
    "Chair" to listOf("2S", "CC", "EC"),
    "All" to listOf("SL", "2S", "3E", "3A", "2A", "1A", "CC", "EC")
)

private const val HISTORY_PREFS = "sukhad_yatra_history"

private fun loadJourneyList(context: Context, key: String): List<SavedJourneyItem> {
    val raw = context.getSharedPreferences(HISTORY_PREFS, Context.MODE_PRIVATE).getString(key, "[]") ?: "[]"
    return runCatching {
        val arr = JSONArray(raw)
        (0 until arr.length()).mapNotNull { i ->
            val o = arr.optJSONObject(i) ?: return@mapNotNull null
            SavedJourneyItem(
                origin = o.optString("origin"),
                dest = o.optString("dest"),
                date = o.optString("date"),
                mode = o.optString("mode", "rail"),
                preference = o.optString("preference", "balanced"),
                bestPrice = if (o.isNull("bestPrice")) null else o.optDouble("bestPrice"),
                originCode = o.optString("originCode", ""),
                destCode = o.optString("destCode", "")
            )
        }
    }.getOrDefault(emptyList())
}

private fun saveJourneyList(context: Context, key: String, items: List<SavedJourneyItem>) {
    val arr = JSONArray()
    items.take(12).forEach { item ->
        arr.put(JSONObject().apply {
            put("origin", item.origin)
            put("dest", item.dest)
            put("date", item.date)
            put("mode", item.mode)
            put("preference", item.preference)
            if (item.bestPrice != null) put("bestPrice", item.bestPrice) else put("bestPrice", JSONObject.NULL)
            put("originCode", item.originCode)
            put("destCode", item.destCode)
        })
    }
    context.getSharedPreferences(HISTORY_PREFS, Context.MODE_PRIVATE).edit().putString(key, arr.toString()).apply()
}

private fun fmtDur(min: Int): String = if (min < 60) "${min}m" else "${min / 60}h %02dm".format(min % 60)

private fun fmtInr(amount: Double): String = "₹%,d".format(amount.toInt())

private fun nextDayCount(depHhmm: String, durationMin: Int): Int {
    val parts = depHhmm.split(":")
    val start = (parts.getOrNull(0)?.toIntOrNull() ?: 0) * 60 + (parts.getOrNull(1)?.toIntOrNull() ?: 0)
    return (start + durationMin) / 1440
}

private fun openUrlSafe(context: Context, url: String) {
    if (!AppUpdater.isSafeHttpsUrl(url)) return
    runCatching {
        context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url.trim())))
    }
}

private fun copyToClipboard(context: Context, label: String, text: String) {
    val cb = context.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager ?: return
    cb.setPrimaryClip(ClipData.newPlainText(label, text))
}

private fun buildItineraryText(originName: String, destName: String, route: RouteOption): String = buildString {
    val t1 = route.transitLeg
    val t2 = route.connectingLeg
    val mid = route.transferHub
    appendLine("Sukhad Yatra — #${route.rank}: $originName → $destName")
    appendLine("Total: ${fmtInr(route.totalCostInr)} · Door-to-Door: ${fmtDur(route.totalDurationMinutes)}")
    appendLine("1. First mile (${route.firstMileLeg.roadDistanceKm} km): ${fmtDur(route.firstMileLeg.durationMinutes)} · ${fmtInr(route.firstMileLeg.costInr)}")
    appendLine("2. ${t1.serviceId} ${t1.serviceName} (${t1.cabinOrClass}): ${route.originHub.code} ${t1.departureTime} → ${mid?.code ?: route.destHub.code} ${t1.arrivalTime} (${t1.availability.rawLabel}) · ${fmtInr(t1.costInr)}")
    if (mid != null && t2 != null) {
        appendLine("   Transfer at ${mid.code}: ${fmtDur(route.transferBufferMinutes)} layover")
        appendLine("3. ${t2.serviceId} ${t2.serviceName} (${t2.cabinOrClass}): ${mid.code} ${t2.departureTime} → ${route.destHub.code} ${t2.arrivalTime} (${t2.availability.rawLabel}) · ${fmtInr(t2.costInr)}")
    }
    append("Last mile (${route.lastMileLeg.roadDistanceKm} km): ${fmtDur(route.lastMileLeg.durationMinutes)} · ${fmtInr(route.lastMileLeg.costInr)}")
}

private fun launchCalendarReminder(context: Context, info: BookingWindowInfo, origin: String, dest: String) {
    val isArp = !info.arpIsOpen
    val targetDate = runCatching { LocalDate.parse(if (isArp) info.arpOpenDate else info.tatkalDate) }.getOrNull() ?: return
    val ist = ZoneId.of("Asia/Kolkata")
    val startMs = LocalDateTime.of(targetDate.year, targetDate.monthValue, targetDate.dayOfMonth, if (isArp) 7 else 9, 55)
        .atZone(ist).toInstant().toEpochMilli()
    val endMs = startMs + (if (isArp) 20L else 80L) * 60_000L
    val title = if (isArp) "IRCTC 60-day Booking Opens: $origin → $dest" else "Tatkal (AC 10:00 / SL 11:00): $origin → $dest"
    val desc = if (isArp) {
        "General ARP opens at 08:00 IST for journey on ${info.travelDate}."
    } else {
        "AC Tatkal opens at 10:00 IST, Non-AC (SL/2S) at 11:00 IST for ${info.travelDate}."
    }
    val intent = Intent(Intent.ACTION_INSERT).apply {
        data = CalendarContract.Events.CONTENT_URI
        putExtra(CalendarContract.EXTRA_EVENT_BEGIN_TIME, startMs)
        putExtra(CalendarContract.EXTRA_EVENT_END_TIME, endMs)
        putExtra(CalendarContract.Events.TITLE, title)
        putExtra(CalendarContract.Events.DESCRIPTION, desc)
    }
    runCatching { context.startActivity(intent) }
}

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val catalog = AssetCatalog(applicationContext)
        val cache = ApiDiskCache(applicationContext)
        val irctcClient = IrctcDevClient(catalog.envConfig, cache)
        val flightClient = IgnavFlightClient(catalog.envConfig, cache)
        val backendClient = BackendApiClient(catalog.envConfig, applicationContext)

        setContent {
            val prefs = remember { getSharedPreferences(HISTORY_PREFS, Context.MODE_PRIVATE) }
            var isDarkTheme by remember { mutableStateOf(prefs.getBoolean("dark_theme", true)) }
            MaterialTheme(colorScheme = if (isDarkTheme) AppDarkColors else AppLightColors) {
                SukhadYatraScreen(
                    catalog = catalog,
                    irctcClient = irctcClient,
                    flightClient = flightClient,
                    backendClient = backendClient,
                    isDarkTheme = isDarkTheme,
                    onToggleTheme = {
                        isDarkTheme = !isDarkTheme
                        prefs.edit().putBoolean("dark_theme", isDarkTheme).apply()
                    }
                )
            }
        }
    }
}

@Composable
private fun AtlasLogoIcon(modifier: Modifier = Modifier) {
    Box(
        modifier = modifier
            .size(32.dp)
            .clip(RoundedCornerShape(9.dp)),
        contentAlignment = Alignment.Center
    ) {
        Image(
            painter = painterResource(id = R.drawable.ic_launcher_background),
            contentDescription = null,
            contentScale = ContentScale.Crop,
            modifier = Modifier.fillMaxSize()
        )
        Image(
            painter = painterResource(id = R.drawable.ic_launcher_foreground),
            contentDescription = "Sukhad Yatra",
            contentScale = ContentScale.Crop,
            modifier = Modifier.fillMaxSize().scale(1.28f)
        )
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun SukhadYatraScreen(
    catalog: AssetCatalog,
    irctcClient: IrctcDevClient,
    flightClient: IgnavFlightClient,
    backendClient: BackendApiClient,
    isDarkTheme: Boolean,
    onToggleTheme: () -> Unit
) {
    val p = atlasPalette(isDarkTheme)
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    val focusManager = LocalFocusManager.current
    val keyboardController = LocalSoftwareKeyboardController.current
    val env = catalog.envConfig
    val snackbarHostState = remember { SnackbarHostState() }

    val appPrefs = remember { context.getSharedPreferences(HISTORY_PREFS, Context.MODE_PRIVATE) }
    var availableUpdate by remember { mutableStateOf<UpdateInfo?>(null) }
    var originCity by remember { mutableStateOf(env.defaultOriginCity) }
    var originCode by remember { mutableStateOf("") }
    var destCity by remember { mutableStateOf(env.defaultDestinationCity) }
    var destCode by remember { mutableStateOf("") }
    var stationsOnly by remember { mutableStateOf(appPrefs.getBoolean("stations_only", false)) }
    var dateText by remember { mutableStateOf(LocalDate.now().plusDays(10).toString()) }
    var originRadiusKm by remember { mutableFloatStateOf(env.defaultOriginRadiusKm.toFloat().coerceIn(10f, 250f)) }
    var destRadiusKm by remember { mutableFloatStateOf(env.defaultDestRadiusKm.toFloat().coerceIn(10f, 250f)) }
    var preference by remember { mutableStateOf(PreferenceMode.BALANCED) }
    var modeChoice by remember { mutableStateOf("rail") }
    var selectedClasses by remember { mutableStateOf(setOf("SL", "3A")) }
    var strictClasses by remember { mutableStateOf(false) }
    var maxBudgetText by remember { mutableStateOf("") }
    var timeWindow by remember { mutableStateOf(TimeWindowConfig()) }
    var useMock by remember { mutableStateOf(env.useMockProviders) }
    var customTokenDraft by remember { mutableStateOf(backendClient.getEffectiveToken()) }

    // In-memory CAPTCHA pass (never persisted to disk)
    var captchaToken by remember { mutableStateOf<String?>(null) }
    var captchaUsesRemaining by remember { mutableIntStateOf(0) }
    var localCaptchaVerifiedUses by remember { mutableIntStateOf(0) }
    var showCaptchaDialog by remember { mutableStateOf(false) }
    var captchaChallenge by remember { mutableStateOf<CaptchaChallenge?>(null) }
    var captchaLoading by remember { mutableStateOf(false) }
    var captchaVerifying by remember { mutableStateOf(false) }
    var captchaError by remember { mutableStateOf("") }
    var pendingSearchAfterCaptcha by remember { mutableStateOf(false) }

    var showFilters by remember { mutableStateOf(false) }
    var showDatePicker by remember { mutableStateOf(false) }
    var showSettings by remember { mutableStateOf(false) }
    var showSaved by remember { mutableStateOf(false) }
    var showSearchDock by remember { mutableStateOf(true) }
    var showSummaryDetails by remember { mutableStateOf(false) }
    var bookingWindowWarning by remember { mutableStateOf<String?>(null) }

    // Tabs: routes | map | hubs | compare
    var activeTab by remember { mutableStateOf("routes") }
    var resultFilter by remember { mutableStateOf("all") }
    var sortBy by remember { mutableStateOf("score") }
    var sortMenuOpen by remember { mutableStateOf(false) }

    var recentJourneys by remember { mutableStateOf(loadJourneyList(context, "recent")) }
    var savedJourneys by remember { mutableStateOf(loadJourneyList(context, "saved")) }

    var activeJob by remember { mutableStateOf<Job?>(null) }
    var isSearching by remember { mutableStateOf(false) }
    var searchElapsedSec by remember { mutableIntStateOf(0) }
    var statusText by remember { mutableStateOf("") }
    var statusIsError by remember { mutableStateOf(false) }

    var currentResult by remember { mutableStateOf<OptimizationResult?>(null) }
    var preview by remember { mutableStateOf<NearbyHubsPreview?>(null) }
    var selectedRouteIdx by remember { mutableIntStateOf(0) }
    var expandedIdx by remember { mutableIntStateOf(0) }

    val classChoiceString = remember(selectedClasses, strictClasses) {
        when {
            selectedClasses == setOf("SL", "3A") && !strictClasses -> "SL+3AC"
            selectedClasses == setOf("SL", "3A", "2A") && !strictClasses -> "SL+3AC+2AC"
            selectedClasses.size == 1 -> selectedClasses.first()
            selectedClasses.isEmpty() -> "Auto (Best 1)"
            else -> "SL+3AC"
        }
    }

    val activeFilterCount = remember(originRadiusKm, destRadiusKm, maxBudgetText, strictClasses, selectedClasses, timeWindow) {
        var c = 0
        if (originRadiusKm.toInt() != 80) c++
        if (destRadiusKm.toInt() != 80) c++
        if (maxBudgetText.isNotBlank()) c++
        if (strictClasses) c++
        if (selectedClasses != setOf("SL", "3A")) c++
        if (timeWindow.isActive()) c++
        if (timeWindow.strict) c++
        c
    }

    val daysAhead = remember(dateText) {
        runCatching { ChronoUnit.DAYS.between(LocalDate.now(), LocalDate.parse(dateText.trim())).toInt() }.getOrDefault(0)
    }

    LaunchedEffect(Unit) {
        launch(Dispatchers.IO) { backendClient.wakeIfNeeded() }
        val found = withContext(Dispatchers.IO) { AppUpdater.checkForUpdate(context, env.githubRepo) }
        if (found != null) availableUpdate = found
    }

    // Live nearby hubs preview for the Atlas Map (passes selected station code!)
    LaunchedEffect(originCity, originCode, destCity, destCode, originRadiusKm, destRadiusKm) {
        delay(260L)
        val o = originCity.trim()
        val d = destCity.trim()
        if (o.isEmpty() && d.isEmpty()) return@LaunchedEffect
        val fetched = withContext(Dispatchers.IO) {
            if (backendClient.isConfigured()) {
                backendClient.fetchNearbyHubs(
                    origin = o,
                    dest = d,
                    originRadiusKm = originRadiusKm.toDouble(),
                    destRadiusKm = destRadiusKm.toDouble(),
                    originCode = originCode,
                    destCode = destCode
                )
            } else null
        }
        if (fetched != null) {
            preview = fetched
        } else {
            val oLoc = runCatching { catalog.resolveCity(o, originCode.ifEmpty { null }) }.getOrNull()
            val dLoc = runCatching { catalog.resolveCity(d, destCode.ifEmpty { null }) }.getOrNull()
            if (oLoc != null || dLoc != null) {
                val incO = oLoc?.let { loc ->
                    catalog.hubs.map { h -> h.copy(distanceFromOriginKm = ((GeoUtils.haversineKm(loc.latitude to loc.longitude, h.latitude to h.longitude) * 10).toInt() / 10.0)) }
                        .filter { (it.distanceFromOriginKm ?: 999.0) <= originRadiusKm }
                        .sortedBy { it.distanceFromOriginKm }
                }.orEmpty()
                val excO = oLoc?.let { loc ->
                    catalog.hubs.map { h -> h.copy(distanceFromOriginKm = ((GeoUtils.haversineKm(loc.latitude to loc.longitude, h.latitude to h.longitude) * 10).toInt() / 10.0)) }
                        .filter { (it.distanceFromOriginKm ?: 0.0) > originRadiusKm }
                        .sortedBy { it.distanceFromOriginKm }
                        .take(8)
                }.orEmpty()
                val incD = dLoc?.let { loc ->
                    catalog.hubs.map { h -> h.copy(distanceFromDestKm = ((GeoUtils.haversineKm(loc.latitude to loc.longitude, h.latitude to h.longitude) * 10).toInt() / 10.0)) }
                        .filter { (it.distanceFromDestKm ?: 999.0) <= destRadiusKm }
                        .sortedBy { it.distanceFromDestKm }
                }.orEmpty()
                val excD = dLoc?.let { loc ->
                    catalog.hubs.map { h -> h.copy(distanceFromDestKm = ((GeoUtils.haversineKm(loc.latitude to loc.longitude, h.latitude to h.longitude) * 10).toInt() / 10.0)) }
                        .filter { (it.distanceFromDestKm ?: 0.0) > destRadiusKm }
                        .sortedBy { it.distanceFromDestKm }
                        .take(8)
                }.orEmpty()
                val corr = if (oLoc != null && dLoc != null) {
                    (GeoUtils.haversineKm(oLoc.latitude to oLoc.longitude, dLoc.latitude to dLoc.longitude) * 10).toInt() / 10.0
                } else null
                preview = NearbyHubsPreview(oLoc, dLoc, corr, incO, excO, incD, excD)
            }
        }
    }

    LaunchedEffect(isSearching) {
        if (isSearching) {
            searchElapsedSec = 0
            while (isActive) { delay(1000L); searchElapsedSec += 1 }
        }
    }

    fun loadCaptchaChallenge(initialError: String = "") {
        captchaError = initialError
        captchaLoading = true
        val useServerCaptcha = !useMock && backendClient.isConfigured()
        scope.launch {
            try {
                val loaded = withContext(Dispatchers.IO) {
                    if (useServerCaptcha) backendClient.fetchCaptchaChallenge()
                    else LocalCaptchaGenerator.generate()
                }
                captchaChallenge = loaded
            } catch (e: Exception) {
                captchaChallenge = null
                captchaError = e.message ?: "Unable to load CAPTCHA challenge."
            } finally {
                captchaLoading = false
            }
        }
    }

    fun requestCaptcha(initialError: String = "", resumeSearch: Boolean = true) {
        pendingSearchAfterCaptcha = resumeSearch
        showCaptchaDialog = true
        loadCaptchaChallenge(initialError)
    }

    fun startSearch() {
        focusManager.clearFocus(force = true)
        keyboardController?.hide()
        val travelDate = runCatching { LocalDate.parse(dateText.trim()) }.getOrNull()
        if (travelDate == null) {
            statusText = "Invalid date — use YYYY-MM-DD."
            statusIsError = true
            return
        }
        val dAhead = ChronoUnit.DAYS.between(LocalDate.now(), travelDate)
        if (modeChoice == "rail" && dAhead > 60L) {
            bookingWindowWarning = "Date ($travelDate) is ${dAhead}d away, beyond Indian Railways' 60-day ARP. Pick an earlier date or switch to Flights / All."
            return
        }
        if (modeChoice == "all" && dAhead > 60L) {
            bookingWindowWarning = "Date ($travelDate) is ${dAhead}d away — checking flights only (beyond 60-day rail ARP)."
        }

        val useBackend = !useMock && backendClient.isConfigured()
        if (useBackend) {
            if (captchaToken.isNullOrBlank()) {
                requestCaptcha(resumeSearch = true)
                return
            }
        } else {
            if (localCaptchaVerifiedUses <= 0) {
                requestCaptcha(resumeSearch = true)
                return
            }
            localCaptchaVerifiedUses = (localCaptchaVerifiedUses - 1).coerceAtLeast(0)
        }

        val budget = maxBudgetText.trim().toDoubleOrNull()
        val exactClasses = selectedClasses.toList().takeIf { it.isNotEmpty() }
        activeJob?.cancel()
        activeJob = scope.launch {
            isSearching = true
            statusIsError = false
            statusText = ""
            showSummaryDetails = false
            showFilters = false
            currentResult = null
            val modeFilter = when (modeChoice) {
                "rail" -> TransportMode.RAIL
                "flight" -> TransportMode.FLIGHT
                else -> null
            }
            try {
                val res = withContext(Dispatchers.IO) {
                    if (useBackend) {
                        backendClient.optimize(
                            originCityName = originCity,
                            destCityName = destCity,
                            travelDate = travelDate,
                            originRadiusKm = originRadiusKm.toDouble(),
                            destRadiusKm = destRadiusKm.toDouble(),
                            preference = preference,
                            modeFilter = modeFilter,
                            classChoice = classChoiceString,
                            maxBudgetInr = budget,
                            maxRailPairs = env.maxRailPairs,
                            maxTrainsTotal = env.irctcDevMaxTrainsTotal,
                            useMock = false,
                            timeWindow = timeWindow,
                            originStationCode = originCode.ifBlank { null },
                            destStationCode = destCode.ifBlank { null },
                            preferredClassesOverride = exactClasses,
                            strictClassesOverride = strictClasses,
                            captchaToken = captchaToken,
                            onCaptchaUsesRemaining = { left ->
                                scope.launch(Dispatchers.Main) {
                                    captchaUsesRemaining = left
                                    if (left <= 0) captchaToken = null
                                }
                            },
                            onRetry = { next, total ->
                                scope.launch(Dispatchers.Main) {
                                    statusText = "Waking server… retrying ($next/$total)"
                                }
                            }
                        )
                    } else {
                        OptimizerEngine.optimizeBatch(
                            catalog = catalog,
                            irctcClient = irctcClient,
                            flightClient = flightClient,
                            originCityName = originCity,
                            destCityName = destCity,
                            travelDate = travelDate,
                            originRadiusKm = originRadiusKm.toDouble(),
                            destRadiusKm = destRadiusKm.toDouble(),
                            preference = preference,
                            modeFilter = modeFilter,
                            classChoice = classChoiceString,
                            maxBudgetInr = budget,
                            useMock = useMock,
                            maxRailPairs = env.maxRailPairs,
                            maxTrainsTotal = env.irctcDevMaxTrainsTotal,
                            timeWindow = timeWindow,
                            originStationCode = originCode.ifBlank { null },
                            destStationCode = destCode.ifBlank { null },
                            preferredClassesOverride = exactClasses,
                            strictClassesOverride = strictClasses
                        )
                    }
                }
                currentResult = res
                selectedRouteIdx = 0
                expandedIdx = 0
                resultFilter = "all"
                activeTab = "routes"
                statusText = ""
                if (res.routes.isNotEmpty()) showSearchDock = false
                val entry = SavedJourneyItem(
                    res.originCity.name,
                    res.destCity.name,
                    dateText,
                    modeChoice,
                    preference.id,
                    res.routes.firstOrNull()?.totalCostInr,
                    originCode = originCode,
                    destCode = destCode
                )
                val nextRecent = listOf(entry) + recentJourneys.filterNot { it.origin == entry.origin && it.dest == entry.dest && it.date == entry.date }
                recentJourneys = nextRecent.take(8)
                saveJourneyList(context, "recent", recentJourneys)
            } catch (_: CancellationException) {
                statusText = "Search cancelled."
            } catch (sig: CaptchaRequiredSignal) {
                captchaToken = null
                captchaUsesRemaining = 0
                requestCaptcha(initialError = sig.message ?: "Please complete CAPTCHA verification.", resumeSearch = true)
            } catch (e: Exception) {
                statusIsError = true
                statusText = e.message ?: "Search failed."
            } finally {
                isSearching = false
            }
        }
    }

    fun applyQuick(
        from: String,
        to: String,
        dStr: String = dateText,
        m: String = "all",
        pref: PreferenceMode = preference,
        fromCode: String = "",
        toCode: String = ""
    ) {
        originCity = from; originCode = fromCode
        destCity = to; destCode = toCode
        dateText = dStr; modeChoice = m; preference = pref
        startSearch()
    }

    val allRoutes = currentResult?.routes.orEmpty()
    val filteredRoutes = remember(allRoutes, resultFilter, sortBy) {
        var list = allRoutes.mapIndexed { idx, r -> idx to r }
        list = when (resultFilter) {
            "direct" -> list.filter { it.second.transferHub == null }
            "transfer" -> list.filter { it.second.transferHub != null }
            "confirmed" -> list.filter { it.second.transitLeg.availability.statusType in setOf(AvailabilityType.AVL, AvailabilityType.CNF) }
            "window" -> list.filter { it.second.timeWindowMatch }
            "rail" -> list.filter { it.second.transitLeg.mode == TransportMode.RAIL }
            "flight" -> list.filter { it.second.transitLeg.mode == TransportMode.FLIGHT }
            else -> list
        }
        when (sortBy) {
            "cost" -> list.sortedBy { it.second.totalCostInr }
            "time" -> list.sortedBy { it.second.totalDurationMinutes }
            "dep" -> list.sortedBy { it.second.transitLeg.departureTime }
            "arr" -> list.sortedBy { it.second.connectingLeg?.arrivalTime ?: it.second.transitLeg.arrivalTime }
            else -> list.sortedBy { it.second.rank }
        }
    }

    Scaffold(
        containerColor = p.bg,
        snackbarHost = { SnackbarHost(snackbarHostState) },
        topBar = {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .background(p.bg)
                    .statusBarsPadding()
                    .padding(horizontal = 10.dp, vertical = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    modifier = Modifier.weight(1f).clickable {
                        currentResult = null; activeTab = "routes"; statusText = ""; showSearchDock = true
                    }
                ) {
                    AtlasLogoIcon()
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                        Text("Sukhad Yatra", fontWeight = FontWeight.ExtraBold, fontSize = 15.sp, color = p.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        Surface(
                            shape = CircleShape,
                            color = p.accentSoft,
                            border = BorderStroke(1.dp, p.accent.copy(alpha = 0.4f))
                        ) {
                            Text("ATLAS", modifier = Modifier.padding(horizontal = 5.dp, vertical = 1.dp), fontSize = 8.sp, fontWeight = FontWeight.Bold, color = p.accent)
                        }
                    }
                }
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    // Demo / Live toggle pill
                    Surface(
                        onClick = {
                            useMock = !useMock
                            scope.launch { snackbarHostState.showSnackbar(if (useMock) "Demo mode enabled" else "Live API mode enabled") }
                        },
                        shape = CircleShape,
                        color = p.elevated,
                        border = BorderStroke(1.dp, p.border)
                    ) {
                        Row(
                            modifier = Modifier.padding(horizontal = 7.dp, vertical = 4.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(4.dp)
                        ) {
                            Box(modifier = Modifier.size(6.dp).clip(CircleShape).background(if (useMock) p.bus else p.origin))
                            Text(if (useMock) "Demo" else "Live", fontSize = 10.sp, fontWeight = FontWeight.Bold, color = p.text)
                        }
                    }
                    HeaderIconBtn("★", p) { showSaved = true }
                    HeaderIconBtn("⚙", p) { showSettings = true }
                    HeaderIconBtn(if (isDarkTheme) "☀" else "☾", p, onToggleTheme)
                }
            }
        }
    ) { padding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding)
                .padding(horizontal = 10.dp)
        ) {
            // Compact collapsible Search Command Dock (auto-collapses after results load)
            if (!showSearchDock && !isSearching) {
                Surface(
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(12.dp),
                    color = p.elevated,
                    border = BorderStroke(1.dp, p.border)
                ) {
                    val modeLabel = when (modeChoice) {
                        "rail" -> "Trains"
                        "flight" -> "Flights"
                        else -> "All"
                    }
                    Column(
                        modifier = Modifier.padding(horizontal = 10.dp, vertical = 7.dp),
                        verticalArrangement = Arrangement.spacedBy(5.dp),
                        horizontalAlignment = Alignment.CenterHorizontally
                    ) {
                        Text(
                            "$originCity → $destCity · $modeLabel · $dateText",
                            fontSize = 12.sp,
                            fontWeight = FontWeight.Bold,
                            color = p.text,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis
                        )
                        Button(
                            onClick = { showSearchDock = true },
                            shape = RoundedCornerShape(9.dp),
                            colors = ButtonDefaults.buttonColors(containerColor = p.accentSoft, contentColor = p.accent),
                            contentPadding = PaddingValues(horizontal = 16.dp, vertical = 0.dp),
                            modifier = Modifier.fillMaxWidth().height(32.dp)
                        ) {
                            Text("Edit Search ▾", fontSize = 12.sp, fontWeight = FontWeight.Bold)
                        }
                    }
                }
            } else {
                Surface(
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(14.dp),
                    color = p.elevated,
                    border = BorderStroke(1.dp, p.border),
                    tonalElevation = 1.dp
                ) {
                    Column(modifier = Modifier.padding(8.dp), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                        // From / Swap / To (Station Search directly from main database)
                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                            SmartCityAutocomplete(
                                label = "From",
                                dotColor = p.origin,
                                value = originCity,
                                selectedCode = originCode,
                                onValueChange = { text, code ->
                                    originCity = text
                                    originCode = code
                                },
                                stationsOnly = stationsOnly,
                                catalog = catalog,
                                backendClient = backendClient,
                                p = p,
                                modifier = Modifier.weight(1f)
                            )
                            Surface(
                                onClick = {
                                    val tmp = originCity; originCity = destCity; destCity = tmp
                                    val tmpC = originCode; originCode = destCode; destCode = tmpC
                                },
                                shape = RoundedCornerShape(10.dp),
                                color = p.subtle,
                                border = BorderStroke(1.dp, p.border),
                                modifier = Modifier.size(width = 34.dp, height = 44.dp)
                            ) {
                                Box(contentAlignment = Alignment.Center) {
                                    Text("⇄", fontWeight = FontWeight.Bold, fontSize = 15.sp, color = p.text)
                                }
                            }
                            SmartCityAutocomplete(
                                label = "To",
                                dotColor = p.dest,
                                value = destCity,
                                selectedCode = destCode,
                                onValueChange = { text, code ->
                                    destCity = text
                                    destCode = code
                                },
                                stationsOnly = stationsOnly,
                                catalog = catalog,
                                backendClient = backendClient,
                                p = p,
                                modifier = Modifier.weight(1f)
                            )
                        }

                        // Date + Calendar + Compact Filters chip on one single row
                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                            OutlinedTextField(
                                value = dateText,
                                onValueChange = { dateText = it },
                                label = {
                                    Text(
                                        when {
                                            daysAhead < 0 -> "Date (Past!)"
                                            daysAhead > 180 -> "Date (>${180}d limit)"
                                            daysAhead > 60 -> "Date (+${daysAhead}d · Air)"
                                            else -> "Date (+${daysAhead}d)"
                                        },
                                        fontSize = 10.sp
                                    )
                                },
                                singleLine = true,
                                shape = RoundedCornerShape(10.dp),
                                modifier = Modifier.weight(1f)
                            )
                            Surface(
                                onClick = { showDatePicker = true },
                                shape = RoundedCornerShape(10.dp),
                                color = p.subtle,
                                border = BorderStroke(1.dp, p.border),
                                modifier = Modifier.size(width = 42.dp, height = 44.dp)
                            ) {
                                Box(contentAlignment = Alignment.Center) { Text("📅", fontSize = 15.sp) }
                            }
                            PillBtn(
                                if (activeFilterCount > 0) "Filters ($activeFilterCount) ▾" else "Filters ▾",
                                showFilters || activeFilterCount > 0,
                                p.accentSoft,
                                p.accent,
                                p
                            ) { showFilters = !showFilters }
                        }

                        // Segmented Mode + CTA + optional Hide Dock button
                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            Row(
                                modifier = Modifier
                                    .weight(1.35f)
                                    .clip(RoundedCornerShape(10.dp))
                                    .background(p.subtle)
                                    .border(1.dp, p.border, RoundedCornerShape(10.dp))
                                    .padding(2.dp)
                            ) {
                                listOf("rail" to "Trains", "flight" to "Flights", "all" to "All").forEach { (id, label) ->
                                    val active = modeChoice == id
                                    Box(
                                        modifier = Modifier
                                            .weight(1f)
                                            .clip(RoundedCornerShape(8.dp))
                                            .background(if (active) p.elevated else Color.Transparent)
                                            .clickable { modeChoice = id }
                                            .padding(vertical = 6.dp),
                                        contentAlignment = Alignment.Center
                                    ) {
                                        Text(label, fontSize = 11.5.sp, fontWeight = FontWeight.Bold, color = if (active) p.text else p.muted)
                                    }
                                }
                            }
                            Button(
                                onClick = { if (isSearching) activeJob?.cancel() else startSearch() },
                                shape = RoundedCornerShape(10.dp),
                                colors = ButtonDefaults.buttonColors(containerColor = p.accent, contentColor = p.accentFg),
                                modifier = Modifier.weight(1f).height(36.dp),
                                contentPadding = PaddingValues(horizontal = 8.dp)
                            ) {
                                if (isSearching) {
                                    CircularProgressIndicator(modifier = Modifier.size(13.dp), strokeWidth = 2.dp, color = p.accentFg)
                                    Spacer(Modifier.width(5.dp))
                                    Text("Stop", fontWeight = FontWeight.Bold, fontSize = 12.sp)
                                } else {
                                    Text(
                                        when (modeChoice) { "rail" -> "Find Trains"; "flight" -> "Find Flights"; else -> "Find Routes" },
                                        fontWeight = FontWeight.Bold,
                                        fontSize = 12.sp,
                                        maxLines = 1
                                    )
                                }
                            }
                            if (currentResult != null) {
                                Surface(
                                    onClick = { showSearchDock = false },
                                    shape = RoundedCornerShape(9.dp),
                                    color = p.subtle,
                                    border = BorderStroke(1.dp, p.border),
                                    modifier = Modifier.size(36.dp)
                                ) {
                                    Box(contentAlignment = Alignment.Center) {
                                        Text("▴", fontSize = 13.sp, fontWeight = FontWeight.Bold, color = p.muted)
                                    }
                                }
                            }
                        }

                        // Expandable Filters drawer (includes Quick dates + Priority + Radii + Budget + Classes + Time Window)
                        if (showFilters) {
                            HorizontalDivider(color = p.border)
                            Column(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .heightIn(max = 260.dp)
                                    .verticalScroll(rememberScrollState()),
                                verticalArrangement = Arrangement.spacedBy(7.dp)
                            ) {
                                Text("Quick dates", fontSize = 11.sp, fontWeight = FontWeight.Bold, color = p.muted)
                                Row(
                                    modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                                    horizontalArrangement = Arrangement.spacedBy(5.dp)
                                ) {
                                    listOf(1 to "Tmrw", 3 to "+3d", 10 to "+10d", 30 to "+30d", 60 to "+60d", 90 to "+90d Air").forEach { (off, lbl) ->
                                        val sel = daysAhead == off
                                        PillBtn(lbl, sel, p.accentSoft, p.accent, p) {
                                            dateText = LocalDate.now().plusDays(off.toLong()).toString()
                                            if (off > 60 && modeChoice == "rail") modeChoice = "all"
                                        }
                                    }
                                }

                                Text("Priority", fontSize = 11.sp, fontWeight = FontWeight.Bold, color = p.muted)
                                Row(
                                    modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                                    horizontalArrangement = Arrangement.spacedBy(5.dp)
                                ) {
                                    PreferenceMode.entries.forEach { pm ->
                                        val act = preference == pm
                                        PillBtn(pm.label, act, p.text, p.elevated, p) { preference = pm }
                                    }
                                }

                                // Radii sliders
                                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                                    Column(modifier = Modifier.weight(1f)) {
                                        Text("Origin radius: ${originRadiusKm.toInt()} km", fontSize = 11.sp, fontWeight = FontWeight.SemiBold, color = p.muted)
                                        Slider(value = originRadiusKm, onValueChange = { originRadiusKm = (it / 5f).toInt() * 5f }, valueRange = 10f..250f)
                                    }
                                    Column(modifier = Modifier.weight(1f)) {
                                    Text("Dest radius: ${destRadiusKm.toInt()} km", fontSize = 11.sp, fontWeight = FontWeight.SemiBold, color = p.muted)
                                    Slider(value = destRadiusKm, onValueChange = { destRadiusKm = (it / 5f).toInt() * 5f }, valueRange = 10f..250f)
                                }
                            }

                            OutlinedTextField(
                                value = maxBudgetText,
                                onValueChange = { maxBudgetText = it },
                                label = { Text("Max total budget (₹)") },
                                placeholder = { Text("No limit") },
                                singleLine = true,
                                shape = RoundedCornerShape(10.dp),
                                modifier = Modifier.fillMaxWidth()
                            )

                            // Class chips & presets
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.SpaceBetween,
                                verticalAlignment = Alignment.CenterVertically
                            ) {
                                Text("Classes", fontSize = 11.sp, fontWeight = FontWeight.Bold, color = p.muted)
                                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                    CLASS_PRESETS.forEach { (lbl, set) ->
                                        Text(lbl, fontSize = 11.sp, fontWeight = FontWeight.SemiBold, color = p.accent, modifier = Modifier.clickable { selectedClasses = set.toSet() })
                                    }
                                }
                            }
                            Row(
                                modifier = Modifier.horizontalScroll(rememberScrollState()),
                                horizontalArrangement = Arrangement.spacedBy(5.dp)
                            ) {
                                listOf("SL", "2S", "3E", "3A", "2A", "1A", "CC", "EC").forEach { cls ->
                                    val on = cls in selectedClasses
                                    PillBtn(cls, on, p.accent, p.accentFg, p) {
                                        selectedClasses = if (on) selectedClasses - cls else selectedClasses + cls
                                    }
                                }
                            }
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Checkbox(checked = strictClasses, onCheckedChange = { strictClasses = it })
                                Text("Strict class match only", fontSize = 11.sp, color = p.muted)
                            }

                            // Time Window Optimization
                            Surface(
                                shape = RoundedCornerShape(12.dp),
                                color = p.bg,
                                border = BorderStroke(1.dp, p.border)
                            ) {
                                Column(modifier = Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(7.dp)) {
                                    Text("Time window optimization", fontSize = 12.sp, fontWeight = FontWeight.Bold, color = p.text)
                                    Row(
                                        modifier = Modifier.horizontalScroll(rememberScrollState()),
                                        horizontalArrangement = Arrangement.spacedBy(6.dp)
                                    ) {
                                        val presets = listOf(
                                            "Anytime" to TimeWindowConfig(),
                                            "Morning" to TimeWindowConfig(departAfter = "05:00", departBefore = "12:00"),
                                            "Afternoon" to TimeWindowConfig(departAfter = "12:00", departBefore = "17:00"),
                                            "Evening" to TimeWindowConfig(departAfter = "17:00", departBefore = "21:00"),
                                            "Overnight" to TimeWindowConfig(departAfter = "20:00", departBefore = "06:00", arriveBefore = "10:30", preferOvernight = true)
                                        )
                                        presets.forEach { (lbl, cfg) ->
                                            val sel = timeWindow.departAfter == cfg.departAfter &&
                                                timeWindow.departBefore == cfg.departBefore &&
                                                timeWindow.preferOvernight == cfg.preferOvernight
                                            PillBtn(lbl, sel, p.accentSoft, p.accent, p) {
                                                timeWindow = cfg.copy(strict = timeWindow.strict)
                                            }
                                        }
                                    }
                                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                        OutlinedTextField(
                                            value = timeWindow.departAfter,
                                            onValueChange = { timeWindow = timeWindow.copy(departAfter = it) },
                                            label = { Text("Dep after", fontSize = 10.sp) },
                                            placeholder = { Text("20:00") },
                                            singleLine = true,
                                            modifier = Modifier.weight(1f)
                                        )
                                        OutlinedTextField(
                                            value = timeWindow.departBefore,
                                            onValueChange = { timeWindow = timeWindow.copy(departBefore = it) },
                                            label = { Text("Dep before", fontSize = 10.sp) },
                                            placeholder = { Text("06:00") },
                                            singleLine = true,
                                            modifier = Modifier.weight(1f)
                                        )
                                    }
                                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                        OutlinedTextField(
                                            value = timeWindow.arriveAfter,
                                            onValueChange = { timeWindow = timeWindow.copy(arriveAfter = it) },
                                            label = { Text("Arr after", fontSize = 10.sp) },
                                            placeholder = { Text("05:00") },
                                            singleLine = true,
                                            modifier = Modifier.weight(1f)
                                        )
                                        OutlinedTextField(
                                            value = timeWindow.arriveBefore,
                                            onValueChange = { timeWindow = timeWindow.copy(arriveBefore = it) },
                                            label = { Text("Arr before", fontSize = 10.sp) },
                                            placeholder = { Text("10:30") },
                                            singleLine = true,
                                            modifier = Modifier.weight(1f)
                                        )
                                    }
                                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                                        Row(verticalAlignment = Alignment.CenterVertically) {
                                            Checkbox(checked = timeWindow.preferOvernight, onCheckedChange = { timeWindow = timeWindow.copy(preferOvernight = it) })
                                            Text("Overnight bonus", fontSize = 11.sp, color = p.muted)
                                        }
                                        Row(verticalAlignment = Alignment.CenterVertically) {
                                            Checkbox(checked = timeWindow.strict, onCheckedChange = { timeWindow = timeWindow.copy(strict = it) })
                                            Text("Hide off-window", fontSize = 11.sp, color = p.muted)
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
            }

            Spacer(Modifier.height(5.dp))

            // Tab Switcher: Routes | Map | Hubs | Compare
            val hubsTotal = if (currentResult != null) {
                currentResult!!.includedOriginHubs.size + currentResult!!.includedDestHubs.size
            } else {
                (preview?.includedOriginHubs?.size ?: 0) + (preview?.includedDestHubs?.size ?: 0)
            }
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(10.dp))
                    .background(p.elevated)
                    .border(1.dp, p.border, RoundedCornerShape(10.dp))
                    .padding(3.dp),
                horizontalArrangement = Arrangement.spacedBy(3.dp)
            ) {
                listOf(
                    "routes" to "Routes (${allRoutes.size})",
                    "map" to "Map",
                    "hubs" to "Hubs ($hubsTotal)",
                    "compare" to "Compare"
                ).forEach { (id, lbl) ->
                    val active = activeTab == id
                    Box(
                        modifier = Modifier
                            .weight(1f)
                            .clip(RoundedCornerShape(7.dp))
                            .background(if (active) p.accentSoft else Color.Transparent)
                            .clickable { activeTab = id }
                            .padding(vertical = 6.dp),
                        contentAlignment = Alignment.Center
                    ) {
                        Text(lbl, fontSize = 11.sp, fontWeight = FontWeight.Bold, color = if (active) p.accent else p.muted, maxLines = 1)
                    }
                }
            }

            Spacer(Modifier.height(5.dp))

            // Error / Retry banner
            if (statusText.isNotEmpty()) {
                Surface(
                    shape = RoundedCornerShape(12.dp),
                    color = if (statusIsError) p.regBg else p.accentSoft,
                    border = BorderStroke(1.dp, if (statusIsError) p.regFg.copy(alpha = 0.35f) else p.accent.copy(alpha = 0.35f)),
                    modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp)
                ) {
                    Text(
                        statusText,
                        modifier = Modifier.padding(10.dp),
                        fontSize = 12.sp,
                        fontWeight = FontWeight.Medium,
                        color = if (statusIsError) p.regFg else p.text
                    )
                }
            }

            when (activeTab) {
                "map" -> {
                    val mapOrigin = currentResult?.originCity ?: preview?.origin
                    val mapDest = currentResult?.destCity ?: preview?.dest
                    val corrText = when {
                        currentResult != null -> "${currentResult!!.originCity.name} → ${currentResult!!.destCity.name} · ${allRoutes.size} routes"
                        preview?.corridorKm != null -> "${preview?.origin?.name.orEmpty()} → ${preview?.dest?.name.orEmpty()} · ${preview?.corridorKm} km · $hubsTotal hubs"
                        else -> "Pan-India Atlas · ${if (catalog.stationCount > 0) "%,d".format(catalog.stationCount) else "8,100+"} stations"
                    }
                    IndiaAtlasMapCard(
                        origin = mapOrigin,
                        dest = mapDest,
                        originRadiusKm = originRadiusKm.toDouble(),
                        destRadiusKm = destRadiusKm.toDouble(),
                        includedOriginHubs = currentResult?.includedOriginHubs ?: preview?.includedOriginHubs.orEmpty(),
                        excludedOriginHubs = currentResult?.excludedOriginHubs ?: preview?.excludedOriginHubs.orEmpty(),
                        includedDestHubs = currentResult?.includedDestHubs ?: preview?.includedDestHubs.orEmpty(),
                        excludedDestHubs = currentResult?.excludedDestHubs ?: preview?.excludedDestHubs.orEmpty(),
                        routes = allRoutes,
                        selectedRouteIndex = selectedRouteIdx,
                        corridorText = corrText,
                        isDarkTheme = isDarkTheme,
                        modifier = Modifier.fillMaxSize().padding(bottom = 10.dp)
                    )
                }

                "hubs" -> {
                    HubsInspectorView(
                        result = currentResult,
                        preview = preview,
                        originRadiusKm = originRadiusKm.toInt(),
                        destRadiusKm = destRadiusKm.toInt(),
                        ratePerKm = env.firstMileRatePerKm,
                        p = p
                    )
                }

                "compare" -> {
                    CompareTableView(
                        routes = allRoutes,
                        selectedIdx = selectedRouteIdx,
                        p = p,
                        onPickRoute = { idx ->
                            selectedRouteIdx = idx
                            expandedIdx = idx
                            activeTab = "routes"
                        }
                    )
                }

                else -> {
                    LazyColumn(
                        modifier = Modifier.fillMaxSize(),
                        verticalArrangement = Arrangement.spacedBy(9.dp),
                        contentPadding = PaddingValues(bottom = 24.dp)
                    ) {
                        if (isSearching) {
                            val expectedTime = when {
                                useMock -> "~1–2s"
                                modeChoice == "flight" -> "~5–15s"
                                modeChoice == "all" -> "~20–50s"
                                else -> "~15–40s"
                            }
                            item {
                                Surface(
                                    shape = RoundedCornerShape(14.dp),
                                    color = p.elevated,
                                    border = BorderStroke(1.dp, p.border),
                                    modifier = Modifier.fillMaxWidth()
                                ) {
                                    Row(
                                        modifier = Modifier.padding(14.dp),
                                        verticalAlignment = Alignment.CenterVertically,
                                        horizontalArrangement = Arrangement.spacedBy(12.dp)
                                    ) {
                                        CircularProgressIndicator(modifier = Modifier.size(22.dp), strokeWidth = 2.5.dp, color = p.accent)
                                        Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                                            Text("Finding optimal routes… (${searchElapsedSec}s)", fontWeight = FontWeight.Bold, fontSize = 14.sp, color = p.text)
                                            Text("Expected time: $expectedTime", fontSize = 11.5.sp, fontWeight = FontWeight.SemiBold, color = p.accent)
                                            Text(
                                                "It takes a bit of time because we search from all nearby source stations to every destination station as per the filters/radius.",
                                                fontSize = 11.sp,
                                                color = p.muted
                                            )
                                        }
                                    }
                                }
                            }
                        } else if (currentResult == null) {
                            item {
                                EmptyAtlasHome(
                                    recent = recentJourneys,
                                    stationCount = catalog.stationCount,
                                    ratePerKm = env.firstMileRatePerKm.toInt(),
                                    p = p,
                                    onPickCorridor = { c -> applyQuick(c.from, c.to, fromCode = c.fromCode, toCode = c.toCode) },
                                    onPickRecent = { item ->
                                        applyQuick(item.origin, item.dest, item.date, item.mode, PreferenceMode.fromId(item.preference), item.originCode, item.destCode)
                                    }
                                )
                            }
                        } else {
                            // Compact single-row summary toggle (hides Warnings, Tatkal/ARP & KPI cards behind "More info")
                            val trainCnt = allRoutes.count { it.transitLeg.mode == TransportMode.RAIL }
                            val flightCnt = allRoutes.count { it.transitLeg.mode == TransportMode.FLIGHT }
                            val summaryCounts = buildList {
                                if (trainCnt > 0) add(if (trainCnt == 1) "1 train" else "$trainCnt trains")
                                if (flightCnt > 0) add(if (flightCnt == 1) "1 flight" else "$flightCnt flights")
                            }.joinToString(" · ").ifEmpty { "${allRoutes.size} routes" }
                            val warnCount = currentResult!!.warnings.size

                            item {
                                Surface(
                                    shape = RoundedCornerShape(10.dp),
                                    color = p.elevated,
                                    border = BorderStroke(1.dp, p.border),
                                    modifier = Modifier.fillMaxWidth()
                                ) {
                                    Row(
                                        modifier = Modifier.padding(horizontal = 10.dp, vertical = 5.dp),
                                        verticalAlignment = Alignment.CenterVertically,
                                        horizontalArrangement = Arrangement.SpaceBetween
                                    ) {
                                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                            Text(summaryCounts, fontSize = 12.sp, fontWeight = FontWeight.Bold, color = p.text)
                                            if (warnCount > 0 && !showSummaryDetails) {
                                                Text("⚠ $warnCount", fontSize = 10.5.sp, fontWeight = FontWeight.Bold, color = p.racFg)
                                            }
                                        }
                                        Text(
                                            if (showSummaryDetails) "Less ▴" else "More info ▾",
                                            fontSize = 11.5.sp,
                                            fontWeight = FontWeight.Bold,
                                            color = p.accent,
                                            modifier = Modifier
                                                .clip(RoundedCornerShape(6.dp))
                                                .clickable { showSummaryDetails = !showSummaryDetails }
                                                .padding(horizontal = 6.dp, vertical = 2.dp)
                                        )
                                    }
                                }
                            }

                            if (showSummaryDetails) {
                                // Warnings strip
                                currentResult!!.warnings.forEach { w ->
                                    item {
                                        Surface(
                                            shape = RoundedCornerShape(11.dp),
                                            color = p.racBg,
                                            border = BorderStroke(1.dp, p.bus.copy(alpha = 0.3f)),
                                            modifier = Modifier.fillMaxWidth()
                                        ) {
                                            Text("⚠ $w", modifier = Modifier.padding(10.dp), fontSize = 11.5.sp, color = p.racFg)
                                        }
                                    }
                                }

                                // Tatkal & ARP Reminder Strip
                                val info = currentResult!!.bookingInfo
                                if (info != null && modeChoice != "flight") {
                                    item {
                                        Surface(
                                            shape = RoundedCornerShape(12.dp),
                                            color = p.elevated,
                                            border = BorderStroke(1.dp, p.border),
                                            modifier = Modifier.fillMaxWidth()
                                        ) {
                                            Row(
                                                modifier = Modifier.padding(horizontal = 11.dp, vertical = 9.dp),
                                                verticalAlignment = Alignment.CenterVertically,
                                                horizontalArrangement = Arrangement.SpaceBetween
                                            ) {
                                                Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                                                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                                        Surface(
                                                            shape = CircleShape,
                                                            color = if (info.arpIsOpen) p.avlBg else p.racBg
                                                        ) {
                                                            Text(
                                                                if (info.arpIsOpen) "ARP Open" else "ARP in ${info.arpDaysUntilOpen}d",
                                                                modifier = Modifier.padding(horizontal = 7.dp, vertical = 2.dp),
                                                                fontSize = 10.sp,
                                                                fontWeight = FontWeight.Bold,
                                                                color = if (info.arpIsOpen) p.avlFg else p.racFg
                                                            )
                                                        }
                                                        Text("Tatkal AC: ${info.tatkalDate} · 10:00 IST", fontSize = 11.sp, fontWeight = FontWeight.SemiBold, color = p.text)
                                                    }
                                                    Text(
                                                        "Non-AC: 11:00 IST" + (info.leg2TatkalDate?.let { " · Leg 2: $it" } ?: ""),
                                                        fontSize = 10.5.sp,
                                                        color = p.muted
                                                    )
                                                }
                                                Text(
                                                    if (info.arpIsOpen) "+ Alarm" else "+ ARP",
                                                    fontSize = 11.5.sp,
                                                    fontWeight = FontWeight.Bold,
                                                    color = p.accent,
                                                    modifier = Modifier
                                                        .clip(RoundedCornerShape(8.dp))
                                                        .clickable {
                                                            launchCalendarReminder(context, info, currentResult!!.originCity.name, currentResult!!.destCity.name)
                                                        }
                                                        .padding(horizontal = 8.dp, vertical = 4.dp)
                                                )
                                            }
                                        }
                                    }
                                }

                                // KPI Summary Strip
                                if (allRoutes.isNotEmpty()) {
                                    val cheapest = allRoutes.minByOrNull { it.totalCostInr }!!
                                    val fastest = allRoutes.minByOrNull { it.totalDurationMinutes }!!
                                    val confirmed = allRoutes.count { it.transitLeg.availability.statusType in setOf(AvailabilityType.AVL, AvailabilityType.CNF) }
                                    val avgLocal = allRoutes.map { it.firstMileLeg.costInr + it.lastMileLeg.costInr }.average()
                                    item {
                                        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                            KpiMini("Cheapest", fmtInr(cheapest.totalCostInr), "${cheapest.originHub.code}→${cheapest.destHub.code}", p, Modifier.weight(1f))
                                            KpiMini("Fastest", fmtDur(fastest.totalDurationMinutes), fastest.transitLeg.serviceId, p, Modifier.weight(1f))
                                            KpiMini("Confirmed", "$confirmed/${allRoutes.size}", "${allRoutes.count { it.transferHub != null }} 2-leg", p, Modifier.weight(1f))
                                            KpiMini("Avg Local", fmtInr(avgLocal), "₹${env.firstMileRatePerKm.toInt()}/km", p, Modifier.weight(1f))
                                        }
                                    }
                                }
                            }

                            if (allRoutes.isNotEmpty()) {
                                // Filter pills + Sort + Save
                                item {
                                    Row(
                                        modifier = Modifier.fillMaxWidth(),
                                        verticalAlignment = Alignment.CenterVertically,
                                        horizontalArrangement = Arrangement.SpaceBetween
                                    ) {
                                        Row(
                                            modifier = Modifier.weight(1f).horizontalScroll(rememberScrollState()),
                                            horizontalArrangement = Arrangement.spacedBy(5.dp)
                                        ) {
                                            listOf(
                                                "all" to "All",
                                                "direct" to "Direct",
                                                "transfer" to "2-Leg",
                                                "confirmed" to "Confirmed",
                                                "window" to "In Window",
                                                "rail" to "Rail",
                                                "flight" to "Flights"
                                            ).forEach { (id, lbl) ->
                                                PillBtn(lbl, resultFilter == id, p.text, p.elevated, p) { resultFilter = id }
                                            }
                                        }
                                        Spacer(Modifier.width(6.dp))
                                        Box {
                                            Text(
                                                when (sortBy) {
                                                    "cost" -> "Cost ▾"; "time" -> "Fast ▾"; "dep" -> "Dep ▾"; "arr" -> "Arr ▾"; else -> "Rank ▾"
                                                },
                                                fontSize = 11.5.sp,
                                                fontWeight = FontWeight.Bold,
                                                color = p.accent,
                                                modifier = Modifier.clickable { sortMenuOpen = true }.padding(horizontal = 6.dp, vertical = 4.dp)
                                            )
                                            DropdownMenu(expanded = sortMenuOpen, onDismissRequest = { sortMenuOpen = false }) {
                                                listOf("score" to "Recommended", "cost" to "Lowest Cost", "time" to "Fastest", "dep" to "Earliest Departure", "arr" to "Earliest Arrival").forEach { (id, lbl) ->
                                                    DropdownMenuItem(text = { Text(lbl) }, onClick = { sortBy = id; sortMenuOpen = false })
                                                }
                                            }
                                        }
                                    }
                                }
                            } else {
                                item {
                                    Surface(shape = RoundedCornerShape(14.dp), color = p.elevated, border = BorderStroke(1.dp, p.border), modifier = Modifier.fillMaxWidth()) {
                                        Column(modifier = Modifier.padding(18.dp)) {
                                            Text("No viable routes found", fontWeight = FontWeight.Bold, fontSize = 15.sp, color = p.text)
                                            Text("Try widening the radius sliders in Filters, switching mode to All, or relaxing your time window.", fontSize = 12.5.sp, color = p.muted)
                                        }
                                    }
                                }
                            }

                            val cheapestCost = allRoutes.minOfOrNull { it.totalCostInr } ?: 0.0
                            val fastestDur = allRoutes.minOfOrNull { it.totalDurationMinutes } ?: 0

                            itemsIndexed(filteredRoutes, key = { _, pair -> "${pair.first}-${pair.second.rank}-${pair.second.transitLeg.serviceId}-${pair.second.transitLeg.cabinOrClass}" }) { _, (origIdx, route) ->
                                AtlasRouteCard(
                                    route = route,
                                    travelDate = dateText,
                                    selected = origIdx == selectedRouteIdx,
                                    expanded = origIdx == expandedIdx,
                                    isCheapest = route.totalCostInr == cheapestCost,
                                    isFastest = route.totalDurationMinutes == fastestDur,
                                    showWindowBadge = timeWindow.isActive(),
                                    p = p,
                                    onClick = {
                                        selectedRouteIdx = origIdx
                                        expandedIdx = if (expandedIdx == origIdx) -1 else origIdx
                                    },
                                    onCopy = {
                                        copyToClipboard(context, "Sukhad Yatra Itinerary", buildItineraryText(currentResult!!.originCity.name, currentResult!!.destCity.name, route))
                                        scope.launch { snackbarHostState.showSnackbar("Itinerary copied") }
                                    },
                                    onSave = {
                                        val entry = SavedJourneyItem(currentResult!!.originCity.name, currentResult!!.destCity.name, dateText, modeChoice, preference.id, route.totalCostInr, originCode, destCode)
                                        val updated = listOf(entry) + savedJourneys.filterNot { it.origin == entry.origin && it.dest == entry.dest }
                                        savedJourneys = updated.take(12)
                                        saveJourneyList(context, "saved", savedJourneys)
                                        scope.launch { snackbarHostState.showSnackbar("Saved ${entry.origin} → ${entry.dest}") }
                                    },
                                    onOpenUrl = { url -> openUrlSafe(context, url) }
                                )
                            }
                        }
                    }
                }
            }
        }
    }

    // Settings Dialog (Demo mode + Stations-only + App token + Clear History)
    if (showSettings) {
        AlertDialog(
            onDismissRequest = { showSettings = false },
            title = { Text("Settings", fontWeight = FontWeight.Bold) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                        Column(modifier = Modifier.weight(1f)) {
                            Text("Demo / Offline Mock Mode", fontWeight = FontWeight.SemiBold, fontSize = 13.sp)
                            Text("Explore routes without API credits", fontSize = 11.sp, color = p.muted)
                        }
                        Switch(checked = useMock, onCheckedChange = { useMock = it })
                    }
                    Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                        Column(modifier = Modifier.weight(1f)) {
                            Text("Railway Stations Only (Main DB)", fontWeight = FontWeight.SemiBold, fontSize = 13.sp)
                            Text("Search strictly across ${"%,d".format(catalog.stationCount)} indexed stations", fontSize = 11.sp, color = p.muted)
                        }
                        Switch(checked = stationsOnly, onCheckedChange = {
                            stationsOnly = it
                            appPrefs.edit().putBoolean("stations_only", it).apply()
                        })
                    }
                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Text("Backend App Token (optional)", fontWeight = FontWeight.SemiBold, fontSize = 13.sp)
                        OutlinedTextField(
                            value = customTokenDraft,
                            onValueChange = {
                                customTokenDraft = it
                                backendClient.setCustomToken(it)
                            },
                            placeholder = { Text("Leave blank for open server") },
                            visualTransformation = PasswordVisualTransformation(),
                            singleLine = true,
                            shape = RoundedCornerShape(10.dp),
                            modifier = Modifier.fillMaxWidth()
                        )
                    }
                    TextButton(
                        onClick = {
                            recentJourneys = emptyList()
                            savedJourneys = emptyList()
                            saveJourneyList(context, "recent", emptyList())
                            saveJourneyList(context, "saved", emptyList())
                            scope.launch { snackbarHostState.showSnackbar("History cleared") }
                        }
                    ) { Text("Clear saved & recent history") }
                }
            },
            confirmButton = { Button(onClick = { showSettings = false }) { Text("Done") } }
        )
    }

    if (showCaptchaDialog) {
        CaptchaVerifyDialog(
            challenge = captchaChallenge,
            isLoading = captchaLoading,
            isVerifying = captchaVerifying,
            errorText = captchaError,
            accentColor = p.accent,
            accentFgColor = p.accentFg,
            mutedColor = p.muted,
            errorBg = p.regBg,
            errorFg = p.regFg,
            borderColor = p.border,
            onRefresh = { loadCaptchaChallenge() },
            onSubmit = { ans ->
                val ch = captchaChallenge ?: return@CaptchaVerifyDialog
                captchaVerifying = true
                captchaError = ""
                scope.launch {
                    try {
                        if (ch.isLocal) {
                            if (ans.equals(ch.localCode, ignoreCase = true)) {
                                localCaptchaVerifiedUses = 5
                                captchaChallenge = null
                                showCaptchaDialog = false
                                snackbarHostState.showSnackbar("Verified · 5 searches unlocked")
                                if (pendingSearchAfterCaptcha) {
                                    pendingSearchAfterCaptcha = false
                                    startSearch()
                                }
                            } else {
                                loadCaptchaChallenge("Incorrect code. Please try the new challenge.")
                            }
                        } else {
                            val verified = withContext(Dispatchers.IO) {
                                backendClient.verifyCaptchaChallenge(ch.captchaId, ans)
                            }
                            captchaToken = verified.captchaToken
                            captchaUsesRemaining = verified.usesRemaining
                            captchaChallenge = null
                            showCaptchaDialog = false
                            snackbarHostState.showSnackbar("Verified · ${verified.usesRemaining} searches unlocked")
                            if (pendingSearchAfterCaptcha) {
                                pendingSearchAfterCaptcha = false
                                startSearch()
                            }
                        }
                    } catch (sig: CaptchaRequiredSignal) {
                        val msg = sig.message ?: "Incorrect CAPTCHA."
                        if ("new challenge" in msg.lowercase() || "expired" in msg.lowercase() || "not found" in msg.lowercase()) {
                            loadCaptchaChallenge(msg)
                        } else {
                            captchaError = msg
                        }
                    } catch (e: Exception) {
                        captchaError = e.message ?: "Verification failed."
                    } finally {
                        captchaVerifying = false
                    }
                }
            },
            onDismiss = {
                showCaptchaDialog = false
                pendingSearchAfterCaptcha = false
            }
        )
    }

    // Saved & Recent Dialog
    if (showSaved) {
        AlertDialog(
            onDismissRequest = { showSaved = false },
            title = { Text("Saved & Recent", fontWeight = FontWeight.Bold) },
            text = {
                Column(modifier = Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Saved (${savedJourneys.size})", fontWeight = FontWeight.Bold, fontSize = 12.sp, color = p.muted)
                    if (savedJourneys.isEmpty()) Text("No saved corridors yet.", fontSize = 12.sp, color = p.muted)
                    savedJourneys.forEach { item ->
                        Surface(
                            onClick = { showSaved = false; applyQuick(item.origin, item.dest, item.date, item.mode, PreferenceMode.fromId(item.preference), item.originCode, item.destCode) },
                            shape = RoundedCornerShape(10.dp),
                            color = p.subtle
                        ) {
                            Row(modifier = Modifier.fillMaxWidth().padding(10.dp), horizontalArrangement = Arrangement.SpaceBetween) {
                                Text("${item.origin} → ${item.dest}", fontWeight = FontWeight.SemiBold, fontSize = 13.sp)
                                Text(item.bestPrice?.let { fmtInr(it) } ?: item.date, fontSize = 11.5.sp, color = p.accent)
                            }
                        }
                    }
                    Spacer(Modifier.height(4.dp))
                    Text("Recent (${recentJourneys.size})", fontWeight = FontWeight.Bold, fontSize = 12.sp, color = p.muted)
                    if (recentJourneys.isEmpty()) Text("No recent searches yet.", fontSize = 12.sp, color = p.muted)
                    recentJourneys.forEach { item ->
                        Surface(
                            onClick = { showSaved = false; applyQuick(item.origin, item.dest, item.date, item.mode, PreferenceMode.fromId(item.preference), item.originCode, item.destCode) },
                            shape = RoundedCornerShape(10.dp),
                            color = p.subtle
                        ) {
                            Row(modifier = Modifier.fillMaxWidth().padding(10.dp), horizontalArrangement = Arrangement.SpaceBetween) {
                                Text("${item.origin} → ${item.dest}", fontWeight = FontWeight.SemiBold, fontSize = 13.sp)
                                Text(item.date, fontSize = 11.5.sp, color = p.muted)
                            }
                        }
                    }
                }
            },
            confirmButton = { TextButton(onClick = { showSaved = false }) { Text("Close") } }
        )
    }

    availableUpdate?.let { info ->
        AlertDialog(
            onDismissRequest = { availableUpdate = null },
            title = { Text("Update Available (v${info.version})") },
            text = { Text(info.releaseNotes.ifEmpty { "A newer version of Sukhad Yatra is available." }, fontSize = 13.sp, maxLines = 8, overflow = TextOverflow.Ellipsis) },
            confirmButton = {
                Button(onClick = { AppUpdater.openInBrowser(context, info.apkUrl.ifEmpty { info.releaseUrl }); availableUpdate = null }) {
                    Text("Download")
                }
            },
            dismissButton = { TextButton(onClick = { availableUpdate = null }) { Text("Later") } }
        )
    }

    bookingWindowWarning?.let { message ->
        AlertDialog(
            onDismissRequest = { bookingWindowWarning = null },
            title = { Text("Booking Window Notice") },
            text = { Text(message, fontSize = 13.sp) },
            confirmButton = { Button(onClick = { bookingWindowWarning = null }) { Text("OK") } }
        )
    }

    if (showDatePicker) {
        val initMs = runCatching {
            LocalDate.parse(dateText.trim()).atStartOfDay(ZoneOffset.UTC).toInstant().toEpochMilli()
        }.getOrElse { LocalDate.now().plusDays(10).atStartOfDay(ZoneOffset.UTC).toInstant().toEpochMilli() }
        val state = rememberDatePickerState(initialSelectedDateMillis = initMs)
        DatePickerDialog(
            onDismissRequest = { showDatePicker = false },
            confirmButton = {
                TextButton(onClick = {
                    state.selectedDateMillis?.let { dateText = Instant.ofEpochMilli(it).atZone(ZoneOffset.UTC).toLocalDate().toString() }
                    showDatePicker = false
                }) { Text("OK") }
            },
            dismissButton = { TextButton(onClick = { showDatePicker = false }) { Text("Cancel") } }
        ) { DatePicker(state = state) }
    }
}

@Composable
private fun HeaderIconBtn(icon: String, p: AtlasPalette, onClick: () -> Unit) {
    Surface(
        onClick = onClick,
        shape = RoundedCornerShape(10.dp),
        color = p.elevated,
        border = BorderStroke(1.dp, p.border),
        modifier = Modifier.size(34.dp)
    ) {
        Box(contentAlignment = Alignment.Center) {
            Text(icon, fontSize = 14.sp, color = p.muted, fontWeight = FontWeight.SemiBold)
        }
    }
}

@Composable
private fun PillBtn(label: String, active: Boolean, activeBg: Color, activeFg: Color, p: AtlasPalette, onClick: () -> Unit) {
    Surface(
        onClick = onClick,
        shape = CircleShape,
        color = if (active) activeBg else p.subtle,
        border = BorderStroke(1.dp, if (active) activeFg.copy(alpha = 0.35f) else p.border)
    ) {
        Text(
            label,
            modifier = Modifier.padding(horizontal = 10.dp, vertical = 5.dp),
            fontSize = 11.sp,
            fontWeight = FontWeight.SemiBold,
            color = if (active) activeFg else p.muted,
            maxLines = 1
        )
    }
}

@Composable
private fun KpiMini(label: String, value: String, sub: String, p: AtlasPalette, modifier: Modifier = Modifier) {
    Surface(
        modifier = modifier,
        shape = RoundedCornerShape(12.dp),
        color = p.elevated,
        border = BorderStroke(1.dp, p.border)
    ) {
        Column(modifier = Modifier.padding(horizontal = 8.dp, vertical = 8.dp)) {
            Text(label.uppercase(), fontSize = 9.sp, fontWeight = FontWeight.Bold, color = p.muted, maxLines = 1)
            Text(value, fontSize = 14.sp, fontWeight = FontWeight.ExtraBold, color = p.text, maxLines = 1)
            Text(sub, fontSize = 9.5.sp, color = p.muted, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
    }
}

@Composable
private fun EmptyAtlasHome(
    recent: List<SavedJourneyItem>,
    stationCount: Int,
    ratePerKm: Int,
    p: AtlasPalette,
    onPickCorridor: (PopularCorridor) -> Unit,
    onPickRecent: (SavedJourneyItem) -> Unit
) {
    val countLabel = if (stationCount > 0) "%,d".format(stationCount) else "8,100+"
    Surface(
        shape = RoundedCornerShape(16.dp),
        color = p.elevated,
        border = BorderStroke(1.dp, p.border),
        modifier = Modifier.fillMaxWidth()
    ) {
        Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Text("Search anywhere across India", fontWeight = FontWeight.ExtraBold, fontSize = 17.sp, color = p.text)
            Text(
                "Search $countLabel Indian Railways stations directly from the main database (plus city aliases & live OpenStreetMap places). Compares door-to-door time, total cost (incl. ₹$ratePerKm/km local transfer), and waitlist odds.",
                fontSize = 12.5.sp,
                color = p.muted
            )
            Text("POPULAR CORRIDORS", fontSize = 10.sp, fontWeight = FontWeight.Bold, color = p.muted)
            POPULAR_CORRIDORS.chunked(2).forEach { row ->
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    row.forEach { c ->
                        Surface(
                            onClick = { onPickCorridor(c) },
                            shape = RoundedCornerShape(12.dp),
                            color = p.bg,
                            border = BorderStroke(1.dp, p.border),
                            modifier = Modifier.weight(1f)
                        ) {
                            Column(modifier = Modifier.padding(10.dp)) {
                                Text("${c.from} → ${c.to}", fontWeight = FontWeight.Bold, fontSize = 12.5.sp, color = p.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                Text(c.note, fontSize = 10.5.sp, color = p.muted, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            }
                        }
                    }
                }
            }
            if (recent.isNotEmpty()) {
                Text("RECENT SEARCHES", fontSize = 10.sp, fontWeight = FontWeight.Bold, color = p.muted)
                recent.take(3).forEach { r ->
                    Surface(
                        onClick = { onPickRecent(r) },
                        shape = RoundedCornerShape(11.dp),
                        color = p.bg,
                        border = BorderStroke(1.dp, p.border),
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Row(modifier = Modifier.padding(horizontal = 12.dp, vertical = 9.dp), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                            Column {
                                Text("${r.origin} → ${r.dest}", fontWeight = FontWeight.SemiBold, fontSize = 13.sp, color = p.text)
                                Text("${r.date} · ${r.mode} · ${r.preference}", fontSize = 11.sp, color = p.muted)
                            }
                            Text("→", color = p.accent, fontWeight = FontWeight.Bold)
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun AtlasRouteCard(
    route: RouteOption,
    travelDate: String,
    selected: Boolean,
    expanded: Boolean,
    isCheapest: Boolean,
    isFastest: Boolean,
    showWindowBadge: Boolean,
    p: AtlasPalette,
    onClick: () -> Unit,
    onCopy: () -> Unit,
    onSave: () -> Unit,
    onOpenUrl: (String) -> Unit
) {
    val t1 = route.transitLeg
    val t2 = route.connectingLeg
    val mid = route.transferHub
    val isFlight = t1.mode == TransportMode.FLIGHT
    val isTx = mid != null && t2 != null

    val avail = t1.availability
    val (avBg, avFg) = when (avail.statusType) {
        AvailabilityType.AVL, AvailabilityType.CNF -> p.avlBg to p.avlFg
        AvailabilityType.RAC -> p.racBg to p.racFg
        AvailabilityType.REGRET -> p.regBg to p.regFg
        else -> p.wlBg to p.wlFg
    }

    val finalArr = t2?.arrivalTime ?: t1.arrivalTime
    val transitMin = t1.durationMinutes + (if (isTx) route.transferBufferMinutes + (t2?.durationMinutes ?: 0) else 0)
    val plusDays = nextDayCount(t1.departureTime, transitMin)
    val localCost = route.firstMileLeg.costInr + route.lastMileLeg.costInr
    val ticketCost = t1.costInr + (if (isTx) t2?.costInr ?: 0.0 else 0.0)

    Surface(
        modifier = Modifier.fillMaxWidth().clickable(onClick = onClick),
        shape = RoundedCornerShape(16.dp),
        color = p.elevated,
        border = BorderStroke(if (selected) 1.6.dp else 1.dp, if (selected) p.accent else p.border)
    ) {
        Column(modifier = Modifier.padding(13.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            // Top badges + Price
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                Row(
                    modifier = Modifier.weight(1f).horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(5.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    TagChip("#${route.rank}", if (route.rank == 1) p.accent else p.subtle, if (route.rank == 1) p.accentFg else p.text)
                    when {
                        route.rank == 1 -> TagChip("Best Overall", p.accentSoft, p.accent)
                        isCheapest -> TagChip("Cheapest", p.accentSoft, p.accent)
                        isFastest -> TagChip("Fastest", p.accentSoft, p.accent)
                    }
                    TagChip(if (isFlight) "Flight" else "Rail", (if (isFlight) p.flight else p.rail).copy(alpha = 0.14f), if (isFlight) p.flight else p.rail)
                    if (isTx) TagChip("1 Stop · ${mid!!.code}", p.transfer.copy(alpha = 0.14f), p.transfer)
                    TagChip(t1.cabinOrClass, p.subtle, p.muted)
                    TagChip(avail.rawLabel, avBg, avFg)
                    if (showWindowBadge && !route.timeWindowMatch) TagChip("Off-window", p.subtle, p.muted)
                    if (route.delayRiskLevel == "high") TagChip("High risk", p.regBg, p.regFg)
                    else if (route.delayRiskLevel == "moderate") TagChip("Buffer advised", p.racBg, p.racFg)
                }
                Spacer(Modifier.width(8.dp))
                Text(fmtInr(route.totalCostInr), fontWeight = FontWeight.ExtraBold, fontSize = 18.sp, color = p.text)
            }

            // Timeline Row (2-leg shows Origin -> Median -> Dest with timings below each)
            if (isTx) {
                Column(modifier = Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween
                    ) {
                        Column(horizontalAlignment = Alignment.Start, modifier = Modifier.weight(1f)) {
                            Text(route.originHub.code, fontWeight = FontWeight.ExtraBold, fontSize = 15.sp, color = p.text)
                            Text(t1.departureTime, fontSize = 12.sp, fontWeight = FontWeight.Bold, color = p.accent)
                            Text("${route.originHub.distanceFromOriginKm?.let { "%.0f".format(it) } ?: "0"} km", fontSize = 9.5.sp, color = p.muted)
                        }
                        Text("→", fontWeight = FontWeight.Bold, fontSize = 16.sp, color = p.muted)
                        Column(horizontalAlignment = Alignment.CenterHorizontally, modifier = Modifier.weight(1.3f)) {
                            Text(mid!!.code, fontWeight = FontWeight.ExtraBold, fontSize = 15.sp, color = p.transfer)
                            Text("${t1.arrivalTime} / ${t2!!.departureTime}", fontSize = 11.sp, fontWeight = FontWeight.Bold, color = p.text)
                            Text("${fmtDur(route.transferBufferMinutes)} wait", fontSize = 9.5.sp, color = p.muted)
                        }
                        Text("→", fontWeight = FontWeight.Bold, fontSize = 16.sp, color = p.muted)
                        Column(horizontalAlignment = Alignment.End, modifier = Modifier.weight(1f)) {
                            Text(route.destHub.code, fontWeight = FontWeight.ExtraBold, fontSize = 15.sp, color = p.text)
                            Text(if (plusDays > 0) "$finalArr +$plusDays" else finalArr, fontSize = 12.sp, fontWeight = FontWeight.Bold, color = p.accent)
                            Text("${route.destHub.distanceFromDestKm?.let { "%.0f".format(it) } ?: "0"} km", fontSize = 9.5.sp, color = p.muted)
                        }
                    }
                    Text(
                        "${t1.serviceId} (${fmtDur(t1.durationMinutes)})  →  ${t2!!.serviceId} (${fmtDur(t2.durationMinutes)})",
                        fontSize = 10.sp,
                        color = p.muted,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis
                    )
                }
            } else {
                Row(modifier = Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Column(horizontalAlignment = Alignment.Start) {
                        Text(t1.departureTime, fontWeight = FontWeight.ExtraBold, fontSize = 18.sp, color = p.text)
                        Text("${route.originHub.code} · ${route.originHub.city}", fontSize = 11.sp, fontWeight = FontWeight.SemiBold, color = p.muted)
                        Text("${route.originHub.distanceFromOriginKm?.let { "%.1f".format(it) } ?: "0"} km", fontSize = 10.sp, color = p.muted)
                    }
                    Column(modifier = Modifier.weight(1f).padding(horizontal = 10.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                        Text("${fmtDur(route.totalDurationMinutes)} total", fontSize = 11.sp, fontWeight = FontWeight.Bold, color = p.text)
                        Spacer(Modifier.height(4.dp))
                        Box(modifier = Modifier.fillMaxWidth().height(2.5.dp).background(if (isFlight) p.flight else p.rail, CircleShape))
                        Spacer(Modifier.height(4.dp))
                        Text("${t1.serviceId} · ${t1.serviceName}", fontSize = 10.sp, color = p.muted, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    }
                    Column(horizontalAlignment = Alignment.End) {
                        Text(if (plusDays > 0) "$finalArr +$plusDays" else finalArr, fontWeight = FontWeight.ExtraBold, fontSize = 18.sp, color = p.text)
                        Text("${route.destHub.code} · ${route.destHub.city}", fontSize = 11.sp, fontWeight = FontWeight.SemiBold, color = p.muted)
                        Text("${route.destHub.distanceFromDestKm?.let { "%.1f".format(it) } ?: "0"} km", fontSize = 10.sp, color = p.muted)
                    }
                }
            }

            // Proportional Door-to-Door Bar
            val totalD = maxOf(1, route.totalDurationMinutes).toFloat()
            Row(modifier = Modifier.fillMaxWidth().height(6.dp).clip(CircleShape).background(p.subtle), horizontalArrangement = Arrangement.spacedBy(2.dp)) {
                Box(Modifier.weight(maxOf(0.05f, route.firstMileLeg.durationMinutes / totalD)).fillMaxHeight().background(p.bus))
                Box(Modifier.weight(maxOf(0.04f, route.bufferMinutes / totalD)).fillMaxHeight().background(p.border))
                Box(Modifier.weight(maxOf(0.15f, t1.durationMinutes / totalD)).fillMaxHeight().background(if (isFlight) p.flight else p.rail))
                if (isTx) {
                    Box(Modifier.weight(maxOf(0.06f, route.transferBufferMinutes / totalD)).fillMaxHeight().background(p.transfer.copy(alpha = 0.7f)))
                    Box(Modifier.weight(maxOf(0.12f, (t2?.durationMinutes ?: 1) / totalD)).fillMaxHeight().background(p.rail))
                }
                Box(Modifier.weight(maxOf(0.05f, route.lastMileLeg.durationMinutes / totalD)).fillMaxHeight().background(p.bus))
            }

            // Footer summary
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                Text(
                    buildString {
                        append("Ticket ${fmtInr(ticketCost)} · Local ${fmtInr(localCost)}")
                        if (route.reachHubByTime.isNotEmpty()) append(" · Reach ${route.reachHubByTime}")
                    },
                    fontSize = 10.5.sp,
                    color = p.muted
                )
                Text(if (expanded) "Hide ▲" else "Details ▼", fontSize = 11.sp, fontWeight = FontWeight.Bold, color = p.accent)
            }

            // Expanded Breakdown + Advisories + Low-priority links
            if (expanded) {
                HorizontalDivider(color = p.border)
                StepRow("↗", p.bus, "First mile → ${route.originHub.name} (${route.originHub.code})",
                    "${route.firstMileLeg.roadDistanceKm} km · ${fmtDur(route.firstMileLeg.durationMinutes)} + ${route.bufferMinutes}m buffer" +
                        if (route.leaveHomeTime.isNotEmpty()) " · leave ~${route.leaveHomeTime}" else "",
                    fmtInr(route.firstMileLeg.costInr), p)
                StepRow(if (isFlight) "✈" else "●", if (isFlight) p.flight else p.rail, "${t1.serviceId} · ${t1.serviceName}",
                    "${route.originHub.code} ${t1.departureTime} → ${mid?.code ?: route.destHub.code} ${t1.arrivalTime} · ${fmtDur(t1.durationMinutes)} · ${t1.cabinOrClass} · ${t1.availability.rawLabel}",
                    fmtInr(t1.costInr), p)
                if (isTx) {
                    StepRow("⇄", p.transfer, "Transfer at ${mid!!.name} (${mid.code})", "${fmtDur(route.transferBufferMinutes)} layover", "—", p)
                    StepRow("●", p.rail, "${t2!!.serviceId} · ${t2.serviceName}",
                        "${mid.code} ${t2.departureTime} → ${route.destHub.code} ${t2.arrivalTime} · ${fmtDur(t2.durationMinutes)} · ${t2.cabinOrClass} · ${t2.availability.rawLabel}",
                        fmtInr(t2.costInr), p)
                }
                StepRow("↘", p.bus, "Last mile from ${route.destHub.name} (${route.destHub.code})",
                    "${route.lastMileLeg.roadDistanceKm} km · ${fmtDur(route.lastMileLeg.durationMinutes)}" +
                        if (route.finalArrivalTime.isNotEmpty()) " · reach ~${route.finalArrivalTime}" else "",
                    fmtInr(route.lastMileLeg.costInr), p)

                if (route.delayWarnings.isNotEmpty()) {
                    val recBuf = maxOf(route.recommendedBufferMinutes, route.bufferMinutes)
                    Surface(
                        shape = RoundedCornerShape(10.dp),
                        color = when (route.delayRiskLevel) {
                            "high" -> p.regBg.copy(alpha = 0.55f)
                            "moderate" -> p.racBg.copy(alpha = 0.55f)
                            else -> p.bg
                        },
                        border = BorderStroke(1.dp, p.border),
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Column(modifier = Modifier.padding(9.dp), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                            Text("Platform buffer & delay notes (rec. ${recBuf}m at ${route.originHub.code})", fontSize = 11.sp, fontWeight = FontWeight.Bold, color = p.text)
                            route.delayWarnings.forEach { w ->
                                Text("• $w", fontSize = 10.5.sp, color = p.muted)
                            }
                        }
                    }
                }

                HorizontalDivider(color = p.border.copy(alpha = 0.6f))
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        if (isFlight) {
                            Text("Check fares ↗", fontSize = 11.sp, color = p.muted, modifier = Modifier.clickable {
                                val fq = URLEncoder.encode("Flights to ${route.destHub.code} from ${route.originHub.code} on $travelDate", "UTF-8")
                                onOpenUrl("https://www.google.com/travel/flights?q=$fq")
                            })
                        } else {
                            Text("IRCTC ↗", fontSize = 11.sp, color = p.muted, modifier = Modifier.clickable { onOpenUrl("https://www.irctc.co.in/nget/train-search") })
                            Text("NTES status ↗", fontSize = 11.sp, color = p.muted, modifier = Modifier.clickable { onOpenUrl("https://enquiry.indianrail.gov.in/mntes/") })
                        }
                    }
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        Text("Save", fontSize = 11.5.sp, fontWeight = FontWeight.SemiBold, color = p.accent, modifier = Modifier.clickable(onClick = onSave).padding(4.dp))
                        Text("Copy", fontSize = 11.5.sp, fontWeight = FontWeight.SemiBold, color = p.accent, modifier = Modifier.clickable(onClick = onCopy).padding(4.dp))
                    }
                }
            }
        }
    }
}

@Composable
private fun TagChip(text: String, bg: Color, fg: Color) {
    Surface(shape = CircleShape, color = bg) {
        Text(text, modifier = Modifier.padding(horizontal = 7.dp, vertical = 2.dp), fontSize = 10.sp, fontWeight = FontWeight.Bold, color = fg, maxLines = 1)
    }
}

@Composable
private fun StepRow(icon: String, tint: Color, title: String, sub: String, cost: String, p: AtlasPalette) {
    Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.Top) {
        Box(
            modifier = Modifier.size(22.dp).clip(RoundedCornerShape(6.dp)).background(tint.copy(alpha = 0.14f)),
            contentAlignment = Alignment.Center
        ) { Text(icon, fontSize = 11.sp, color = tint, fontWeight = FontWeight.Bold) }
        Column(modifier = Modifier.weight(1f)) {
            Text(title, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = p.text)
            Text(sub, fontSize = 10.5.sp, color = p.muted)
        }
        Text(cost, fontSize = 12.sp, fontWeight = FontWeight.Bold, color = p.text, fontFamily = FontFamily.Monospace)
    }
}

@Composable
private fun HubsInspectorView(
    result: OptimizationResult?,
    preview: NearbyHubsPreview?,
    originRadiusKm: Int,
    destRadiusKm: Int,
    ratePerKm: Double,
    p: AtlasPalette
) {
    val oName = result?.originCity?.name ?: preview?.origin?.name ?: "Origin"
    val dName = result?.destCity?.name ?: preview?.dest?.name ?: "Destination"
    val incO = result?.includedOriginHubs ?: preview?.includedOriginHubs.orEmpty()
    val excO = result?.excludedOriginHubs ?: preview?.excludedOriginHubs.orEmpty()
    val incD = result?.includedDestHubs ?: preview?.includedDestHubs.orEmpty()
    val excD = result?.excludedDestHubs ?: preview?.excludedDestHubs.orEmpty()

    LazyColumn(modifier = Modifier.fillMaxSize(), verticalArrangement = Arrangement.spacedBy(10.dp), contentPadding = PaddingValues(bottom = 20.dp)) {
        item { HubGroupCard(oName, originRadiusKm, incO, excO, true, ratePerKm, p) }
        item { HubGroupCard(dName, destRadiusKm, incD, excD, false, ratePerKm, p) }
    }
}

@Composable
private fun HubGroupCard(
    cityName: String,
    radiusKm: Int,
    included: List<Hub>,
    excluded: List<Hub>,
    isOrigin: Boolean,
    ratePerKm: Double,
    p: AtlasPalette
) {
    Surface(shape = RoundedCornerShape(16.dp), color = p.elevated, border = BorderStroke(1.dp, p.border), modifier = Modifier.fillMaxWidth()) {
        Column(modifier = Modifier.padding(13.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                Text(cityName, fontWeight = FontWeight.ExtraBold, fontSize = 14.sp, color = p.text)
                TagChip("≤$radiusKm km", p.accentSoft, p.accent)
            }
            if (included.isEmpty()) Text("No hubs within $radiusKm km. Widen the radius slider in Filters.", fontSize = 12.sp, color = p.muted)
            included.forEach { h -> HubRowItem(h, isOrigin, false, ratePerKm, p) }
            if (excluded.isNotEmpty()) {
                Text("OUTSIDE RADIUS", fontSize = 10.sp, fontWeight = FontWeight.Bold, color = p.muted, modifier = Modifier.padding(top = 4.dp))
                excluded.take(6).forEach { h -> HubRowItem(h, isOrigin, true, ratePerKm, p) }
            }
        }
    }
}

@Composable
private fun HubRowItem(hub: Hub, isOrigin: Boolean, dimmed: Boolean, ratePerKm: Double, p: AtlasPalette) {
    val d = (if (isOrigin) hub.distanceFromOriginKm else hub.distanceFromDestKm) ?: 0.0
    val est = (d * 1.25 * ratePerKm).toInt()
    val tint = if (hub.mode == TransportMode.FLIGHT) p.flight else p.rail
    Row(
        modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                TagChip(hub.code, tint.copy(alpha = if (dimmed) 0.08f else 0.14f), if (dimmed) p.muted else tint)
                Text(hub.name, fontSize = 12.5.sp, fontWeight = FontWeight.SemiBold, color = if (dimmed) p.muted else p.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
            Text("${hub.city} · ${hub.tier} · ~₹$est local", fontSize = 10.5.sp, color = p.muted)
        }
        Text("%.1f km".format(d), fontSize = 11.5.sp, fontWeight = FontWeight.Bold, color = if (dimmed) p.muted else p.text)
    }
}

@Composable
private fun CompareTableView(
    routes: List<RouteOption>,
    selectedIdx: Int,
    p: AtlasPalette,
    onPickRoute: (Int) -> Unit
) {
    if (routes.isEmpty()) {
        Surface(shape = RoundedCornerShape(14.dp), color = p.elevated, border = BorderStroke(1.dp, p.border), modifier = Modifier.fillMaxWidth()) {
            Text("Run a search to compare costs, times, and statuses side by side.", modifier = Modifier.padding(16.dp), fontSize = 12.5.sp, color = p.muted)
        }
        return
    }
    Surface(shape = RoundedCornerShape(16.dp), color = p.elevated, border = BorderStroke(1.dp, p.border), modifier = Modifier.fillMaxWidth()) {
        Column(modifier = Modifier.horizontalScroll(rememberScrollState()).verticalScroll(rememberScrollState())) {
            Row(modifier = Modifier.background(p.bg).padding(horizontal = 10.dp, vertical = 8.dp), horizontalArrangement = Arrangement.spacedBy(14.dp)) {
                CmpCell("#", 28.dp, true, p)
                CmpCell("Corridor", 110.dp, true, p)
                CmpCell("Service", 84.dp, true, p)
                CmpCell("Status", 78.dp, true, p)
                CmpCell("Total", 66.dp, true, p)
                CmpCell("Local", 56.dp, true, p)
                CmpCell("Time", 66.dp, true, p)
            }
            routes.forEachIndexed { idx, r ->
                val isTx = r.transferHub != null && r.connectingLeg != null
                val corridor = "${r.originHub.code}→${if (isTx) "${r.transferHub!!.code}→" else ""}${r.destHub.code}"
                val local = r.firstMileLeg.costInr + r.lastMileLeg.costInr
                Row(
                    modifier = Modifier
                        .background(if (idx == selectedIdx) p.accentSoft else Color.Transparent)
                        .clickable { onPickRoute(idx) }
                        .padding(horizontal = 10.dp, vertical = 9.dp),
                    horizontalArrangement = Arrangement.spacedBy(14.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    CmpCell("#${r.rank}", 28.dp, false, p, bold = true)
                    CmpCell(corridor, 110.dp, false, p, mono = true)
                    CmpCell("${r.transitLeg.serviceId} (${r.transitLeg.cabinOrClass})", 84.dp, false, p)
                    CmpCell(r.transitLeg.availability.rawLabel, 78.dp, false, p)
                    CmpCell(fmtInr(r.totalCostInr), 66.dp, false, p, bold = true, mono = true)
                    CmpCell(fmtInr(local), 56.dp, false, p, mono = true)
                    CmpCell(fmtDur(r.totalDurationMinutes), 66.dp, false, p, mono = true)
                }
                HorizontalDivider(color = p.border.copy(alpha = 0.6f))
            }
        }
    }
}

@Composable
private fun CmpCell(
    text: String,
    width: androidx.compose.ui.unit.Dp,
    header: Boolean,
    p: AtlasPalette,
    bold: Boolean = false,
    mono: Boolean = false
) {
    Text(
        text,
        modifier = Modifier.width(width),
        fontSize = if (header) 10.5.sp else 11.5.sp,
        fontWeight = if (header || bold) FontWeight.Bold else FontWeight.Normal,
        color = if (header) p.muted else p.text,
        fontFamily = if (mono) FontFamily.Monospace else FontFamily.Default,
        maxLines = 1,
        overflow = TextOverflow.Ellipsis,
        textAlign = TextAlign.Start
    )
}

@Composable
private fun SmartCityAutocomplete(
    label: String,
    dotColor: Color,
    value: String,
    selectedCode: String,
    onValueChange: (String, String) -> Unit,
    stationsOnly: Boolean,
    catalog: AssetCatalog,
    backendClient: BackendApiClient,
    p: AtlasPalette,
    modifier: Modifier = Modifier
) {
    var expanded by remember { mutableStateOf(false) }
    var focused by remember { mutableStateOf(false) }
    var results by remember { mutableStateOf<List<CitySearchItem>>(emptyList()) }

    LaunchedEffect(value, focused, stationsOnly) {
        if (!focused) { results = emptyList(); return@LaunchedEffect }
        val q = value.trim()
        // Immediate local search across all 8,111 stations exported from railways.db
        val local = catalog.searchStations(q, limit = 12, includePlaces = !stationsOnly)
        results = local
        if (backendClient.isConfigured()) {
            delay(if (q.isEmpty()) 80L else 180L)
            val remote = withContext(Dispatchers.IO) {
                backendClient.searchStations(
                    query = q,
                    limit = 15,
                    includePlaces = !stationsOnly,
                    remote = if (stationsOnly || q.length < 3) "never" else "auto"
                )
            }
            if (!remote.isNullOrEmpty()) results = remote
        }
    }

    Box(modifier = modifier) {
        OutlinedTextField(
            value = value,
            onValueChange = { onValueChange(it, ""); expanded = true },
            label = {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    Box(modifier = Modifier.size(7.dp).clip(CircleShape).background(dotColor))
                    Text(
                        if (selectedCode.isNotEmpty()) "$label · $selectedCode" else label,
                        fontSize = 10.5.sp,
                        maxLines = 1
                    )
                }
            },
            placeholder = { Text("Station or code", fontSize = 11.sp, maxLines = 1) },
            singleLine = true,
            shape = RoundedCornerShape(12.dp),
            trailingIcon = if (value.isNotEmpty()) {
                {
                    Text("✕", fontSize = 12.sp, color = p.muted, modifier = Modifier.clickable { onValueChange("", ""); expanded = true }.padding(6.dp))
                }
            } else null,
            modifier = Modifier.fillMaxWidth().onFocusChanged { st ->
                focused = st.isFocused
                if (!st.isFocused) expanded = false
            }
        )
        DropdownMenu(
            expanded = expanded && focused && results.isNotEmpty(),
            onDismissRequest = { expanded = false },
            properties = PopupProperties(focusable = false),
            modifier = Modifier.heightIn(max = 280.dp)
        ) {
            results.forEach { item ->
                DropdownMenuItem(
                    text = {
                        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text(item.name, fontWeight = FontWeight.SemiBold, fontSize = 13.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                val meta = buildList {
                                    if (item.state.isNotEmpty()) add(item.state)
                                    if (item.source == "station" && item.trainCount > 0) add("${item.trainCount} trains")
                                    if (item.aliases.isNotEmpty()) add("also ${item.aliases.first()}")
                                }.joinToString(" · ")
                                if (meta.isNotEmpty()) Text(meta, fontSize = 10.5.sp, color = p.muted, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            }
                            Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                                item.code?.let { TagChip(it, p.subtle, p.text) }
                                val (lbl, bg, fg) = when (item.source) {
                                    "station" -> Triple("DB Stn", p.flight.copy(alpha = 0.12f), p.flight)
                                    "osm" -> Triple("Map", p.bus.copy(alpha = 0.14f), p.bus)
                                    else -> Triple("City", p.accentSoft, p.accent)
                                }
                                TagChip(lbl, bg, fg)
                            }
                        }
                    },
                    onClick = {
                        onValueChange(item.name, item.code?.uppercase().orEmpty())
                        expanded = false
                    }
                )
            }
        }
    }
}
