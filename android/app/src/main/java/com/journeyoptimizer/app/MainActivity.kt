package com.journeyoptimizer.app

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.PopupProperties
import kotlinx.coroutines.*
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneOffset
import java.time.temporal.ChronoUnit

private val AppDarkColors = darkColorScheme(
    primary = Color(0xFF14B8A6),
    onPrimary = Color(0xFF04211E),
    background = Color(0xFF09100F),
    surface = Color(0xFF101917),
    surfaceVariant = Color(0xFF162320),
    onBackground = Color(0xFFEEF6F3),
    onSurface = Color(0xFFEEF6F3),
    onSurfaceVariant = Color(0xFF8DA69E),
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
    secondaryContainer = Color(0xFFE6F5F3),
    onSecondaryContainer = Color(0xFF0D5F59)
)

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val catalog = AssetCatalog(applicationContext)
        val cache = ApiDiskCache(applicationContext)
        val irctcClient = IrctcDevClient(catalog.envConfig, cache)
        val flightClient = IgnavFlightClient(catalog.envConfig, cache)
        val backendClient = BackendApiClient(catalog.envConfig, applicationContext)

        setContent {
            var isDarkTheme by remember { mutableStateOf(true) }
            MaterialTheme(colorScheme = if (isDarkTheme) AppDarkColors else AppLightColors) {
                JourneyOptimizerScreen(
                    catalog = catalog,
                    irctcClient = irctcClient,
                    flightClient = flightClient,
                    backendClient = backendClient,
                    isDarkTheme = isDarkTheme,
                    onToggleTheme = { isDarkTheme = !isDarkTheme }
                )
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun JourneyOptimizerScreen(
    catalog: AssetCatalog,
    irctcClient: IrctcDevClient,
    flightClient: IgnavFlightClient,
    backendClient: BackendApiClient,
    isDarkTheme: Boolean,
    onToggleTheme: () -> Unit
) {
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    val focusManager = LocalFocusManager.current
    val keyboardController = LocalSoftwareKeyboardController.current
    val env = catalog.envConfig
    val cityNames = remember { catalog.cities.map { it.name }.sorted() }

    var availableUpdate by remember { mutableStateOf<UpdateInfo?>(null) }

    LaunchedEffect(Unit) {
        launch(Dispatchers.IO) {
            backendClient.wakeIfNeeded()
        }
        val found = withContext(Dispatchers.IO) {
            AppUpdater.checkForUpdate(context, env.githubRepo)
        }
        if (found != null) {
            availableUpdate = found
        }
    }

    var originCity by remember { mutableStateOf(env.defaultOriginCity) }
    var destCity by remember { mutableStateOf(env.defaultDestinationCity) }
    var dateText by remember { mutableStateOf(LocalDate.now().plusDays(10).toString()) }
    var originRadiusText by remember { mutableStateOf(env.defaultOriginRadiusKm.toInt().toString()) }
    var destRadiusText by remember { mutableStateOf(env.defaultDestRadiusKm.toInt().toString()) }
    var preference by remember { mutableStateOf(PreferenceMode.BALANCED) }
    var modeChoice by remember { mutableStateOf("rail") }
    var classChoice by remember { mutableStateOf("SL+3AC") }
    var maxBudgetText by remember { mutableStateOf("") }
    var useMock by remember { mutableStateOf(env.useMockProviders) }
    var showAdvanced by remember { mutableStateOf(false) }

    var showDatePicker by remember { mutableStateOf(false) }
    var bookingWindowWarning by remember { mutableStateOf<String?>(null) }
    var classPickerOpen by remember { mutableStateOf(false) }
    var modePickerOpen by remember { mutableStateOf(false) }
    var prefPickerOpen by remember { mutableStateOf(false) }

    var activeJob by remember { mutableStateOf<Job?>(null) }
    var isSearching by remember { mutableStateOf(false) }
    var searchElapsedSec by remember { mutableStateOf(0) }
    var estimatedSearchTime by remember { mutableStateOf("~15–40s") }
    var statusBanner by remember { mutableStateOf("Ready — tap 'Find Best Routes' to search (no API calls until tapped).") }
    var hubsSummary by remember { mutableStateOf("") }
    var showSummaryDetails by remember { mutableStateOf(false) }
    var currentResult by remember { mutableStateOf<OptimizationResult?>(null) }
    var expandedKey by remember { mutableStateOf<String?>(null) }

    LaunchedEffect(isSearching) {
        if (isSearching) {
            searchElapsedSec = 0
            while (isActive) {
                delay(1000L)
                searchElapsedSec += 1
            }
        }
    }

    fun startSearch() {
        focusManager.clearFocus(force = true)
        keyboardController?.hide()

        val travelDate = runCatching { LocalDate.parse(dateText.trim()) }.getOrNull()
        if (travelDate == null) {
            statusBanner = "Invalid date — use YYYY-MM-DD (e.g. 2026-12-25)."
            return
        }
        val daysAhead = ChronoUnit.DAYS.between(LocalDate.now(), travelDate)
        if ((modeChoice == "rail" || modeChoice == "all") && daysAhead > 60L) {
            if (modeChoice == "rail") {
                bookingWindowWarning = "The selected date ($travelDate) is $daysAhead days away, which exceeds the 60-day IRCTC advance booking window.\n\nPlease pick a date within 60 days or switch Mode to 'flight' / 'all'."
                statusBanner = "Date exceeds 60-day IRCTC booking window (${daysAhead}d ahead)."
                return
            } else {
                bookingWindowWarning = "The selected date ($travelDate) is $daysAhead days away, which exceeds the 60-day IRCTC advance booking window.\n\nTrains will be skipped for this search; checking flights only (180-day window)."
            }
        }
        val oRadius = originRadiusText.trim().toDoubleOrNull() ?: 80.0
        val dRadius = destRadiusText.trim().toDoubleOrNull() ?: 80.0
        val budget = maxBudgetText.trim().toDoubleOrNull()

        estimatedSearchTime = when {
            useMock -> "~1–2s"
            modeChoice == "flight" -> "~5–15s"
            modeChoice == "all" -> "~20–50s"
            else -> "~15–40s"
        }

        activeJob?.cancel()
        activeJob = scope.launch {
            isSearching = true
            showSummaryDetails = false
            currentResult = null
            statusBanner = "Searching for the best routes..."

            try {
                val res = withContext(Dispatchers.IO) {
                    val modeFilter = when (modeChoice) {
                        "rail" -> TransportMode.RAIL
                        "flight" -> TransportMode.FLIGHT
                        else -> null
                    }
                    if (!useMock && backendClient.isConfigured()) {
                        backendClient.optimize(
                            originCityName = originCity,
                            destCityName = destCity,
                            travelDate = travelDate,
                            originRadiusKm = oRadius,
                            destRadiusKm = dRadius,
                            preference = preference,
                            modeFilter = modeFilter,
                            classChoice = classChoice,
                            maxBudgetInr = budget,
                            maxRailPairs = env.maxRailPairs,
                            maxTrainsTotal = env.irctcDevMaxTrainsTotal,
                            useMock = false,
                            onRetry = { next, total ->
                                scope.launch(Dispatchers.Main) {
                                    statusBanner = "Backend waking up / connection hiccup — retrying ($next/$total)..."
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
                            originRadiusKm = oRadius,
                            destRadiusKm = dRadius,
                            preference = preference,
                            modeFilter = modeFilter,
                            classChoice = classChoice,
                            maxBudgetInr = budget,
                            useMock = useMock,
                            maxRailPairs = env.maxRailPairs,
                            maxTrainsTotal = env.irctcDevMaxTrainsTotal
                        )
                    }
                }
                currentResult = res

                val oCodes = res.includedOriginHubs.take(6).joinToString(", ") { "${it.code}(${it.distanceFromOriginKm?.toInt() ?: 0}km)" }
                val dCodes = res.includedDestHubs.take(6).joinToString(", ") { "${it.code}(${it.distanceFromDestKm?.toInt() ?: 0}km)" }
                val warnTxt = if (res.warnings.isNotEmpty()) "\n${res.warnings.joinToString(" ")}" else ""
                hubsSummary = "From: $oCodes | To: $dCodes$warnTxt"

                val visibleCount = res.routes.size
                statusBanner = if (visibleCount > 0) {
                    val best = res.routes.first()
                    val best2 = best.connectingLeg
                    val mid = best.transferHub
                    val legLabel = if (best.transitLeg.mode == TransportMode.FLIGHT) {
                        "Flight · ₹${best.totalCostInr.toInt()}"
                    } else if (mid != null && best2 != null) {
                        "${best.transitLeg.availability.rawLabel}/${best2.availability.rawLabel} · ₹${best.totalCostInr.toInt()}"
                    } else {
                        "${best.transitLeg.availability.rawLabel} · ₹${best.totalCostInr.toInt()}"
                    }
                    val routeTag = if (mid != null && best2 != null) {
                        "${best.originHub.code}→${mid.code}→${best.destHub.code} ${best.transitLeg.serviceId}+${best2.serviceId}"
                    } else {
                        "${best.originHub.code}→${best.destHub.code} ${best.transitLeg.serviceId}"
                    }
                    "Best #1: $routeTag ($legLabel) [$visibleCount routes]"
                } else {
                    "No viable routes found (${originCity} → ${destCity}, +${res.daysAhead}d)."
                }
            } catch (_: CancellationException) {
                statusBanner = "Search cancelled."
            } catch (e: Exception) {
                statusBanner = "Search error: ${e.message ?: "Unknown error"}"
            } finally {
                isSearching = false
            }
        }
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = {
                    Column {
                        Text("Journey Optimizer", fontWeight = FontWeight.Bold, fontSize = 18.sp)
                        Text(
                            if (backendClient.isConfigured()) {
                                "Connected to backend API"
                            } else if (env.irctcDevApiKey.isNotEmpty()) {
                                "Live irctc.dev ready"
                            } else {
                                "Offline / Mock mode (set BACKEND_URL)"
                            },
                            fontSize = 11.sp,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                },
                actions = {
                    TextButton(onClick = onToggleTheme) {
                        Text(if (isDarkTheme) "☀ Light" else "🌙 Dark")
                    }
                    TextButton(onClick = { showAdvanced = !showAdvanced }) {
                        Text(if (showAdvanced) "Less ▲" else "Options ▼")
                    }
                }
            )
        }
    ) { padding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding)
                .padding(horizontal = 12.dp, vertical = 6.dp)
        ) {
            Card(
                modifier = Modifier.fillMaxWidth(),
                colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.45f))
            ) {
                Column(modifier = Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    // Cities Row: live-typing autocomplete dropdowns (no search button)
                    val buttonShape = RoundedCornerShape(14.dp)
                    val fieldShape = RoundedCornerShape(12.dp)
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp)
                    ) {
                        CityAutocompleteField(
                            label = "From",
                            value = originCity,
                            onValueChange = { originCity = it },
                            cities = cityNames,
                            shape = fieldShape,
                            modifier = Modifier.weight(1f)
                        )
                        FilledTonalButton(
                            onClick = {
                                val tmp = originCity
                                originCity = destCity
                                destCity = tmp
                            },
                            shape = buttonShape,
                            contentPadding = PaddingValues(horizontal = 12.dp, vertical = 10.dp)
                        ) {
                            Text("⇄", fontWeight = FontWeight.Bold)
                        }
                        CityAutocompleteField(
                            label = "To",
                            value = destCity,
                            onValueChange = { destCity = it },
                            cities = cityNames,
                            shape = fieldShape,
                            modifier = Modifier.weight(1f)
                        )
                    }

                    // Date + Calendar
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp)
                    ) {
                        OutlinedTextField(
                            value = dateText,
                            onValueChange = { dateText = it },
                            label = { Text("Date (YYYY-MM-DD)") },
                            singleLine = true,
                            shape = fieldShape,
                            modifier = Modifier.weight(1f)
                        )
                        FilledTonalButton(
                            onClick = { showDatePicker = true },
                            shape = buttonShape,
                            contentPadding = PaddingValues(horizontal = 14.dp, vertical = 12.dp)
                        ) {
                            Text("📅", fontSize = 15.sp)
                        }
                    }

                    // Mode + Class + Search CTA
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp)
                    ) {
                        Box(modifier = Modifier.weight(0.8f)) {
                            OutlinedButton(
                                onClick = { modePickerOpen = true },
                                modifier = Modifier.fillMaxWidth(),
                                shape = buttonShape,
                                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 10.dp)
                            ) {
                                Text(modeChoice, maxLines = 1, fontSize = 12.sp)
                            }
                            DropdownMenu(expanded = modePickerOpen, onDismissRequest = { modePickerOpen = false }) {
                                listOf("rail", "all", "flight").forEach { m ->
                                    DropdownMenuItem(
                                        text = { Text(m) },
                                        onClick = {
                                            modeChoice = m
                                            modePickerOpen = false
                                        }
                                    )
                                }
                            }
                        }

                        Box(modifier = Modifier.weight(1.1f)) {
                            OutlinedButton(
                                onClick = { classPickerOpen = true },
                                modifier = Modifier.fillMaxWidth(),
                                shape = buttonShape,
                                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 10.dp)
                            ) {
                                Text(classChoice, maxLines = 1, overflow = TextOverflow.Ellipsis, fontSize = 12.sp)
                            }
                            DropdownMenu(expanded = classPickerOpen, onDismissRequest = { classPickerOpen = false }) {
                                listOf("SL+3AC", "SL+3AC+2AC", "Auto (Best 1)", "3A", "SL", "3E", "2A", "1A", "CC", "EC", "2S").forEach { c ->
                                    DropdownMenuItem(
                                        text = { Text(c) },
                                        onClick = {
                                            classChoice = c
                                            classPickerOpen = false
                                        }
                                    )
                                }
                            }
                        }

                        Button(
                            onClick = { if (isSearching) activeJob?.cancel() else startSearch() },
                            modifier = Modifier.weight(1.2f),
                            shape = buttonShape,
                            contentPadding = PaddingValues(horizontal = 14.dp, vertical = 10.dp)
                        ) {
                            Text(if (isSearching) "Stop" else "Find Routes", maxLines = 1)
                        }
                    }

                    if (showAdvanced) {
                        HorizontalDivider()
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            listOf(1, 15, 45).forEach { offset ->
                                FilterChip(
                                    selected = false,
                                    onClick = { dateText = LocalDate.now().plusDays(offset.toLong()).toString() },
                                    shape = buttonShape,
                                    label = { Text("+${offset}d", fontSize = 12.sp) }
                                )
                            }
                            Box(modifier = Modifier.weight(1f)) {
                                OutlinedButton(
                                    onClick = { prefPickerOpen = true },
                                    modifier = Modifier.fillMaxWidth(),
                                    shape = buttonShape,
                                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 8.dp)
                                ) {
                                    Text(preference.label, maxLines = 1, overflow = TextOverflow.Ellipsis, fontSize = 12.sp)
                                }
                                DropdownMenu(expanded = prefPickerOpen, onDismissRequest = { prefPickerOpen = false }) {
                                    PreferenceMode.entries.forEach { p ->
                                        DropdownMenuItem(
                                            text = { Text(p.label) },
                                            onClick = {
                                                preference = p
                                                prefPickerOpen = false
                                            }
                                        )
                                    }
                                }
                            }
                        }
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            OutlinedTextField(
                                value = originRadiusText,
                                onValueChange = { originRadiusText = it },
                                label = { Text("Orig km") },
                                singleLine = true,
                                shape = fieldShape,
                                modifier = Modifier.weight(1f)
                            )
                            OutlinedTextField(
                                value = destRadiusText,
                                onValueChange = { destRadiusText = it },
                                label = { Text("Dest km") },
                                singleLine = true,
                                shape = fieldShape,
                                modifier = Modifier.weight(1f)
                            )
                            OutlinedTextField(
                                value = maxBudgetText,
                                onValueChange = { maxBudgetText = it },
                                label = { Text("Max ₹") },
                                singleLine = true,
                                shape = fieldShape,
                                modifier = Modifier.weight(1f)
                            )
                        }
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.End
                        ) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Checkbox(checked = useMock, onCheckedChange = { useMock = it })
                                Text("Offline Mock", fontSize = 13.sp)
                            }
                        }
                    }
                }
            }

            Spacer(modifier = Modifier.height(6.dp))

            val routes = currentResult?.routes.orEmpty()

            // Banner: compact count + "More info" toggle when results are loaded
            Surface(
                modifier = Modifier.fillMaxWidth(),
                shape = MaterialTheme.shapes.small,
                color = MaterialTheme.colorScheme.secondaryContainer.copy(alpha = 0.55f)
            ) {
                if (!isSearching && routes.isNotEmpty()) {
                    val trainCount = routes.count { it.transitLeg.mode == TransportMode.RAIL }
                    val flightCount = routes.count { it.transitLeg.mode == TransportMode.FLIGHT }
                    val summaryParts = buildList {
                        if (trainCount > 0) add(if (trainCount == 1) "1 train" else "$trainCount trains")
                        if (flightCount > 0) add(if (flightCount == 1) "1 flight" else "$flightCount flights")
                    }
                    val countLabel = summaryParts.joinToString(" · ").ifEmpty { "${routes.size} routes" }

                    Column(modifier = Modifier.padding(horizontal = 10.dp, vertical = 4.dp)) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Text(
                                countLabel,
                                fontWeight = FontWeight.SemiBold,
                                fontSize = 13.sp
                            )
                            TextButton(
                                onClick = { showSummaryDetails = !showSummaryDetails },
                                contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp)
                            ) {
                                Text(if (showSummaryDetails) "Less ▴" else "More info ▾", fontSize = 12.sp)
                            }
                        }
                        if (showSummaryDetails) {
                            Text(statusBanner, fontSize = 12.sp, fontWeight = FontWeight.Medium)
                            if (hubsSummary.isNotEmpty()) {
                                Spacer(modifier = Modifier.height(2.dp))
                                Text(hubsSummary, fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                        }
                    }
                } else {
                    Column(modifier = Modifier.padding(horizontal = 10.dp, vertical = 8.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            if (isSearching) {
                                CircularProgressIndicator(modifier = Modifier.size(16.dp), strokeWidth = 2.dp)
                            }
                            Text(statusBanner, fontWeight = FontWeight.SemiBold, fontSize = 13.sp)
                        }
                        if (isSearching) {
                            Spacer(modifier = Modifier.height(4.dp))
                            Text(
                                "Elapsed: ${searchElapsedSec}s  ·  Expected: $estimatedSearchTime",
                                fontSize = 12.sp,
                                fontWeight = FontWeight.Medium,
                                color = MaterialTheme.colorScheme.onSecondaryContainer
                            )
                            Spacer(modifier = Modifier.height(2.dp))
                            Text(
                                "This takes a bit of time because we have to check from every source station to every destination station under the limit.",
                                fontSize = 11.sp,
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                        }
                        if (hubsSummary.isNotEmpty() && !isSearching) {
                            Spacer(modifier = Modifier.height(2.dp))
                            Text(hubsSummary, fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                    }
                }
            }

            Spacer(modifier = Modifier.height(6.dp))

            LazyColumn(
                modifier = Modifier.fillMaxSize(),
                verticalArrangement = Arrangement.spacedBy(8.dp),
                contentPadding = PaddingValues(bottom = 16.dp)
            ) {
                items(
                    routes,
                    key = {
                        "${it.rank}-${it.originHub.code}-${it.transferHub?.code.orEmpty()}-${it.destHub.code}-${it.transitLeg.serviceId}-${it.connectingLeg?.serviceId.orEmpty()}-${it.transitLeg.cabinOrClass}"
                    }
                ) { route ->
                    val rowId = "${route.rank}-${route.transitLeg.serviceId}-${route.connectingLeg?.serviceId.orEmpty()}-${route.transitLeg.cabinOrClass}"
                    RouteCard(
                        route = route,
                        expanded = expandedKey == rowId,
                        isDarkTheme = isDarkTheme,
                        onClick = { expandedKey = if (expandedKey == rowId) null else rowId }
                    )
                }
            }
        }
    }

    availableUpdate?.let { info ->
        AlertDialog(
            onDismissRequest = { availableUpdate = null },
            title = { Text("Update Available (v${info.version})") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (info.releaseNotes.isNotEmpty()) {
                        Text(info.releaseNotes, fontSize = 13.sp, maxLines = 8, overflow = TextOverflow.Ellipsis)
                    } else {
                        Text("A newer version of Journey Optimizer is available on GitHub Releases.", fontSize = 13.sp)
                    }
                    Text(
                        "Tap below to download the new APK in your browser.",
                        fontSize = 12.sp,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
            },
            confirmButton = {
                Button(
                    onClick = {
                        val targetUrl = info.apkUrl.ifEmpty { info.releaseUrl }
                        AppUpdater.openInBrowser(context, targetUrl)
                        availableUpdate = null
                    }
                ) {
                    Text("Download in Browser")
                }
            },
            dismissButton = {
                TextButton(onClick = { availableUpdate = null }) {
                    Text("Later")
                }
            }
        )
    }

    bookingWindowWarning?.let { message ->
        AlertDialog(
            onDismissRequest = { bookingWindowWarning = null },
            title = { Text("Booking Window Exceeded") },
            text = { Text(message, fontSize = 14.sp) },
            confirmButton = {
                Button(onClick = { bookingWindowWarning = null }) {
                    Text("OK")
                }
            }
        )
    }

    if (showDatePicker) {
        val initialMillis = runCatching {
            LocalDate.parse(dateText.trim()).atStartOfDay(ZoneOffset.UTC).toInstant().toEpochMilli()
        }.getOrElse {
            LocalDate.now().plusDays(10).atStartOfDay(ZoneOffset.UTC).toInstant().toEpochMilli()
        }
        val datePickerState = rememberDatePickerState(initialSelectedDateMillis = initialMillis)
        DatePickerDialog(
            onDismissRequest = { showDatePicker = false },
            confirmButton = {
                TextButton(
                    onClick = {
                        datePickerState.selectedDateMillis?.let { millis ->
                            dateText = Instant.ofEpochMilli(millis).atZone(ZoneOffset.UTC).toLocalDate().toString()
                        }
                        showDatePicker = false
                    }
                ) { Text("OK") }
            },
            dismissButton = {
                TextButton(onClick = { showDatePicker = false }) { Text("Cancel") }
            }
        ) {
            DatePicker(state = datePickerState)
        }
    }
}

@Composable
private fun RouteCard(route: RouteOption, expanded: Boolean, isDarkTheme: Boolean, onClick: () -> Unit) {
    val leg = route.transitLeg
    val leg2 = route.connectingLeg
    val mid = route.transferHub
    val avail = leg.availability
    val avlColors = if (isDarkTheme) Color(0xFF064E3B) to Color(0xFF6EE7B7) else Color(0xFFDCFCE7) to Color(0xFF166534)
    val warnColors = if (isDarkTheme) Color(0xFF451A03) to Color(0xFFFCD34D) else Color(0xFFFEF3C7) to Color(0xFF92400E)
    val dangerColors = if (isDarkTheme) Color(0xFF450A0A) to Color(0xFFFCA5A5) else Color(0xFFFEE2E2) to Color(0xFF991B1B)
    fun badgeRank(a: AvailabilityStatus): Int = when (a.statusType) {
        AvailabilityType.AVL, AvailabilityType.CNF -> 0
        AvailabilityType.RAC -> 1
        AvailabilityType.GNWL, AvailabilityType.WL -> if (a.waitlistNumber <= 15) 1 else 2
        AvailabilityType.RLWL -> if (a.waitlistNumber <= 8) 1 else 2
        else -> 2
    }
    val worstRank = maxOf(badgeRank(avail), leg2?.let { badgeRank(it.availability) } ?: 0)
    val (bgColor, textColor) = when (worstRank) {
        0 -> avlColors
        1 -> warnColors
        else -> dangerColors
    }

    fun fmtDur(min: Int): String = if (min < 60) "${min}m" else "${min / 60}h %02dm".format(min % 60)

    Card(
        modifier = Modifier.fillMaxWidth().clickable(onClick = onClick),
        elevation = CardDefaults.cardElevation(defaultElevation = 2.dp)
    ) {
        Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                val corridorText = if (mid != null && leg2 != null) {
                    "#${route.rank} · ${route.originHub.code} → ${mid.code} → ${route.destHub.code}"
                } else {
                    "#${route.rank} · ${route.originHub.code} → ${route.destHub.code}"
                }
                Text(
                    corridorText,
                    fontWeight = FontWeight.Bold,
                    fontSize = 15.sp
                )
                val badgeText = if (leg2 != null) {
                    "${leg.cabinOrClass}+${leg2.cabinOrClass} · ${avail.rawLabel}/${leg2.availability.rawLabel}"
                } else {
                    "${leg.cabinOrClass} · ${avail.rawLabel}"
                }
                Surface(shape = MaterialTheme.shapes.small, color = bgColor) {
                    Text(
                        badgeText,
                        modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.dp),
                        color = textColor,
                        fontWeight = FontWeight.Bold,
                        fontSize = 12.sp
                    )
                }
            }
            Text(
                if (mid != null && leg2 != null) {
                    "2-Leg via ${mid.city}: ${leg.serviceId} → ${leg2.serviceId} (wait ${fmtDur(route.transferBufferMinutes)})"
                } else {
                    "${leg.serviceId} · ${leg.serviceName}"
                },
                fontWeight = FontWeight.Medium,
                fontSize = 13.sp,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis
            )
            Text(
                if (mid != null && leg2 != null) {
                    "${route.originHub.name} → ${mid.name} → ${route.destHub.name}"
                } else {
                    "${route.originHub.name} → ${route.destHub.name}"
                },
                fontSize = 11.sp,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis
            )
            val isNearby = (route.originHub.distanceFromOriginKm ?: 0.0) > 15.0 ||
                (route.destHub.distanceFromDestKm ?: 0.0) > 15.0
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                val endTime = leg2?.arrivalTime ?: leg.arrivalTime
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    Text("${leg.departureTime} → $endTime (${fmtDur(route.totalDurationMinutes)} total)", fontSize = 12.sp)
                    if (isNearby) {
                        Text(
                            "Nearby station",
                            fontSize = 10.sp,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                }
                Text("₹${route.totalCostInr.toInt()}", fontWeight = FontWeight.Bold, fontSize = 14.sp)
            }
            if (expanded) {
                HorizontalDivider(modifier = Modifier.padding(vertical = 4.dp))
                val fm = route.firstMileLeg
                val lm = route.lastMileLeg
                if (mid != null && leg2 != null) {
                    Text("1) First-Mile (${fm.hubCode}): ${fm.roadDistanceKm}km · ${fmtDur(fm.durationMinutes)} · ₹${fm.costInr.toInt()}", fontSize = 12.sp)
                    Text("2) Train 1 (${leg.serviceId} ${leg.cabinOrClass}): ${leg.originHubCode} ${leg.departureTime}→${mid.code} ${leg.arrivalTime} · ₹${leg.costInr.toInt()}", fontSize = 12.sp)
                    Text("3) Transfer at ${mid.name} (${mid.code}): ${fmtDur(route.transferBufferMinutes)} layover", fontSize = 12.sp)
                    Text("4) Train 2 (${leg2.serviceId} ${leg2.cabinOrClass}): ${mid.code} ${leg2.departureTime}→${leg2.destinationCode} ${leg2.arrivalTime} · ₹${leg2.costInr.toInt()}", fontSize = 12.sp)
                    Text("5) Last-Mile (${lm.hubCode}): ${lm.roadDistanceKm}km · ${fmtDur(lm.durationMinutes)} · ₹${lm.costInr.toInt()}", fontSize = 12.sp)
                } else {
                    Text("1) First-Mile (${fm.hubCode}): ${fm.roadDistanceKm}km · ${fmtDur(fm.durationMinutes)} · ₹${fm.costInr.toInt()}", fontSize = 12.sp)
                    Text("2) Train (${leg.serviceId} ${leg.cabinOrClass}): ${fmtDur(leg.durationMinutes)} (+${route.bufferMinutes}m buffer) · ₹${leg.costInr.toInt()}", fontSize = 12.sp)
                    Text("3) Last-Mile (${lm.hubCode}): ${lm.roadDistanceKm}km · ${fmtDur(lm.durationMinutes)} · ₹${lm.costInr.toInt()}", fontSize = 12.sp)
                }
            }
        }
    }
}

@Composable
private fun CityAutocompleteField(
    label: String,
    value: String,
    onValueChange: (String) -> Unit,
    cities: List<String>,
    shape: RoundedCornerShape,
    modifier: Modifier = Modifier
) {
    var expanded by remember { mutableStateOf(false) }
    val filtered = remember(value, cities) {
        val q = value.trim()
        if (q.isBlank() || cities.any { it.equals(q, ignoreCase = true) }) {
            emptyList()
        } else {
            val starts = cities.filter { it.startsWith(q, ignoreCase = true) }
            val contains = cities.filter { it.contains(q, ignoreCase = true) && !it.startsWith(q, ignoreCase = true) }
            (starts + contains).take(8)
        }
    }

    Box(modifier = modifier) {
        OutlinedTextField(
            value = value,
            onValueChange = {
                onValueChange(it)
                expanded = true
            },
            label = { Text(label) },
            singleLine = true,
            shape = shape,
            trailingIcon = if (value.isNotEmpty()) {
                {
                    Text(
                        "✕",
                        fontSize = 13.sp,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier
                            .clickable {
                                onValueChange("")
                                expanded = true
                            }
                            .padding(horizontal = 8.dp, vertical = 4.dp)
                    )
                }
            } else null,
            modifier = Modifier
                .fillMaxWidth()
                .onFocusChanged { state ->
                    if (!state.isFocused) expanded = false
                }
        )
        DropdownMenu(
            expanded = expanded && filtered.isNotEmpty(),
            onDismissRequest = { expanded = false },
            properties = PopupProperties(focusable = false)
        ) {
            filtered.forEach { city ->
                DropdownMenuItem(
                    text = { Text(city) },
                    onClick = {
                        onValueChange(city)
                        expanded = false
                    }
                )
            }
        }
    }
}
