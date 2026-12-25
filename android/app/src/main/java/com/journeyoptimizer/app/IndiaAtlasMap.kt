package com.journeyoptimizer.app

import android.graphics.Paint
import android.graphics.Typeface
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlin.math.*

private const val INDIA_MIN_LON = 66.8
private const val INDIA_MAX_LON = 98.4
private const val INDIA_MIN_LAT = 5.5
private const val INDIA_MAX_LAT = 37.9

private fun latToMercDeg(lat: Double): Double {
    val clamped = lat.coerceIn(-80.0, 80.0)
    val rad = Math.toRadians(clamped)
    return Math.toDegrees(ln(tan(Math.PI / 4.0 + rad / 2.0)))
}

@Composable
fun IndiaAtlasMapCard(
    origin: CityLocation?,
    dest: CityLocation?,
    originRadiusKm: Double,
    destRadiusKm: Double,
    includedOriginHubs: List<Hub>,
    excludedOriginHubs: List<Hub>,
    includedDestHubs: List<Hub>,
    excludedDestHubs: List<Hub>,
    routes: List<RouteOption>,
    selectedRouteIndex: Int,
    corridorText: String,
    isDarkTheme: Boolean,
    modifier: Modifier = Modifier
) {
    val defaultLon = (INDIA_MIN_LON + INDIA_MAX_LON) / 2.0
    val defaultMy = (latToMercDeg(INDIA_MIN_LAT) + latToMercDeg(INDIA_MAX_LAT)) / 2.0

    var camLon by remember { mutableDoubleStateOf(defaultLon) }
    var camMy by remember { mutableDoubleStateOf(defaultMy) }
    var camZoom by remember { mutableFloatStateOf(1f) }
    var lastSize by remember { mutableStateOf(Pair(640f, 520f)) }

    val ocean1 = if (isDarkTheme) Color(0xFF0C1F29) else Color(0xFFEEF6FB)
    val ocean2 = if (isDarkTheme) Color(0xFF08151D) else Color(0xFFD3E7F5)
    val gridColor = if (isDarkTheme) Color(0x145EEAD4) else Color(0x140F4C5C)
    val landFill = if (isDarkTheme) Color(0xFF132520) else Color(0xFFFCFDFA)
    val landStroke = if (isDarkTheme) Color(0xFF3F7565) else Color(0xFF769C88)
    val islandFill = if (isDarkTheme) Color(0xFF162A24) else Color(0xFFE3ECE5)
    val riverColor = if (isDarkTheme) Color(0x4038BDF8) else Color(0x573898D6)
    val labelArgb = (if (isDarkTheme) Color(0xFF9EC0B3) else Color(0xFF324A3F)).toArgb()
    val haloArgb = landFill.toArgb()
    val bgElevated = if (isDarkTheme) Color(0xFF101917) else Color(0xFFFFFFFF)
    val originColor = if (isDarkTheme) Color(0xFF34D399) else Color(0xFF16A34A)
    val destColor = if (isDarkTheme) Color(0xFFFB7185) else Color(0xFFE11D48)
    val railColor = if (isDarkTheme) Color(0xFF2DD4BF) else Color(0xFF0D9488)
    val flightColor = if (isDarkTheme) Color(0xFF60A5FA) else Color(0xFF2563EB)
    val busColor = if (isDarkTheme) Color(0xFFFBBF24) else Color(0xFFD97706)
    val transferColor = if (isDarkTheme) Color(0xFFC084FC) else Color(0xFF7C3AED)
    val mutedColor = if (isDarkTheme) Color(0xFF769188) else Color(0xFF697D73)
    val borderCol = if (isDarkTheme) Color(0xFF213430) else Color(0xFFD8E1DA)

    fun fitCorridor() {
        val pts = mutableListOf<Pair<Double, Double>>()
        origin?.let { pts.add(it.latitude to it.longitude) }
        dest?.let { pts.add(it.latitude to it.longitude) }
        val active = routes.getOrNull(selectedRouteIndex)
        if (active != null) {
            pts.add(active.originHub.latitude to active.originHub.longitude)
            pts.add(active.destHub.latitude to active.destHub.longitude)
            active.transferHub?.let { pts.add(it.latitude to it.longitude) }
        }
        if (pts.isEmpty()) {
            camLon = defaultLon; camMy = defaultMy; camZoom = 1f; return
        }
        if (pts.size == 1) {
            camLon = pts[0].second; camMy = latToMercDeg(pts[0].first); camZoom = 3.2f; return
        }
        var minLat = 90.0; var maxLat = -90.0; var minLon = 180.0; var maxLon = -180.0
        for ((la, lo) in pts) {
            minLat = min(minLat, la); maxLat = max(maxLat, la)
            minLon = min(minLon, lo); maxLon = max(maxLon, lo)
        }
        val rDeg = max(originRadiusKm, destRadiusKm) / 111.0
        minLat -= rDeg * 0.65; maxLat += rDeg * 0.65
        minLon -= rDeg * 0.85; maxLon += rDeg * 0.85

        val w = lastSize.first.toDouble()
        val h = lastSize.second.toDouble()
        val pad = 24.0
        val baseScale = min(
            (w - pad * 2) / (INDIA_MAX_LON - INDIA_MIN_LON),
            (h - pad * 2) / (latToMercDeg(INDIA_MAX_LAT) - latToMercDeg(INDIA_MIN_LAT))
        )
        val lonSpan = max(2.2, maxLon - minLon)
        val mySpan = max(2.2, latToMercDeg(maxLat) - latToMercDeg(minLat))
        val z = min((w * 0.78) / lonSpan / baseScale, (h * 0.76) / mySpan / baseScale)
        camLon = (minLon + maxLon) / 2.0
        camMy = (latToMercDeg(minLat) + latToMercDeg(maxLat)) / 2.0
        camZoom = z.toFloat().coerceIn(1f, 7.5f)
    }

    LaunchedEffect(origin, dest, selectedRouteIndex, routes.size) {
        if (origin != null && dest != null && routes.isNotEmpty()) {
            fitCorridor()
        }
    }

    val refLookup = remember { IndiaGeoData.REFERENCE_CITIES.associateBy { it.name } }

    Box(
        modifier = modifier
            .clip(RoundedCornerShape(18.dp))
            .border(1.dp, borderCol, RoundedCornerShape(18.dp))
            .background(ocean1)
    ) {
        Canvas(
            modifier = Modifier
                .fillMaxSize()
                .pointerInput(Unit) {
                    detectTransformGestures { _, pan, zoom, _ ->
                        val nextZoom = (camZoom * zoom).coerceIn(0.85f, 10f)
                        val w = size.width.toDouble()
                        val h = size.height.toDouble()
                        val baseScale = min(
                            (w - 48.0) / (INDIA_MAX_LON - INDIA_MIN_LON),
                            (h - 48.0) / (latToMercDeg(INDIA_MAX_LAT) - latToMercDeg(INDIA_MIN_LAT))
                        )
                        val scale = baseScale * nextZoom
                        camZoom = nextZoom
                        camLon = (camLon - pan.x / scale).coerceIn(60.0, 104.0)
                        camMy = (camMy + pan.y / scale).coerceIn(latToMercDeg(2.0), latToMercDeg(42.0))
                    }
                }
        ) {
            val w = size.width
            val h = size.height
            lastSize = w to h

            val baseScale = min(
                (w - 48.0) / (INDIA_MAX_LON - INDIA_MIN_LON),
                (h - 48.0) / (latToMercDeg(INDIA_MAX_LAT) - latToMercDeg(INDIA_MIN_LAT))
            )
            val scale = baseScale * camZoom

            fun proj(lat: Double, lon: Double): Offset = Offset(
                x = (w / 2.0 + (lon - camLon) * scale).toFloat(),
                y = (h / 2.0 - (latToMercDeg(lat) - camMy) * scale).toFloat()
            )

            fun kmToPx(km: Double, lat: Double): Float {
                val cosLat = max(0.25, cos(Math.toRadians(lat)))
                return ((km / (111.32 * cosLat)) * scale).toFloat()
            }

            // 1. Ocean background
            drawRect(
                brush = Brush.radialGradient(
                    colors = listOf(ocean1, ocean2),
                    center = Offset(w * 0.45f, h * 0.4f),
                    radius = max(w, h) * 0.78f
                )
            )

            // 2. Graticule
            var lon = 65.0
            while (lon <= 100.0) {
                drawLine(gridColor, proj(5.0, lon), proj(39.0, lon), strokeWidth = 1f)
                lon += 5.0
            }
            var lat = 5.0
            while (lat <= 38.0) {
                drawLine(gridColor, proj(lat, 65.0), proj(lat, 100.0), strokeWidth = 1f)
                lat += 5.0
            }

            // 3. Sri Lanka
            val slPath = Path().apply {
                IndiaGeoData.SRI_LANKA_OUTLINE.forEachIndexed { i, (la, lo) ->
                    val pt = proj(la.toDouble(), lo.toDouble())
                    if (i == 0) moveTo(pt.x, pt.y) else lineTo(pt.x, pt.y)
                }
                close()
            }
            drawPath(slPath, islandFill)

            // 4. India mainland
            val indiaPath = Path().apply {
                IndiaGeoData.INDIA_OUTLINE.forEachIndexed { i, (la, lo) ->
                    val pt = proj(la.toDouble(), lo.toDouble())
                    if (i == 0) moveTo(pt.x, pt.y) else lineTo(pt.x, pt.y)
                }
                close()
            }
            drawPath(indiaPath, landFill)
            drawPath(indiaPath, landStroke, style = Stroke(width = 2.2f, join = StrokeJoin.Round))

            // Islands
            for (poly in IndiaGeoData.ANDAMAN_POLYS) {
                val p = Path().apply {
                    poly.forEachIndexed { i, (la, lo) ->
                        val pt = proj(la.toDouble(), lo.toDouble())
                        if (i == 0) moveTo(pt.x, pt.y) else lineTo(pt.x, pt.y)
                    }
                    close()
                }
                drawPath(p, landFill)
                drawPath(p, landStroke, style = Stroke(width = 1.4f))
            }
            for ((la, lo) in IndiaGeoData.LAKSHADWEEP_DOTS) {
                drawCircle(landStroke, radius = 3.5f, center = proj(la.toDouble(), lo.toDouble()))
            }

            // 5. Smooth major rivers
            for (river in IndiaGeoData.MAJOR_RIVERS) {
                if (river.size < 2) continue
                val pts = river.map { (la, lo) -> proj(la.toDouble(), lo.toDouble()) }
                val rp = Path().apply {
                    moveTo(pts[0].x, pts[0].y)
                    for (i in 1 until pts.size - 1) {
                        val mx = (pts[i].x + pts[i + 1].x) / 2f
                        val my = (pts[i].y + pts[i + 1].y) / 2f
                        quadraticTo(pts[i].x, pts[i].y, mx, my)
                    }
                    lineTo(pts.last().x, pts.last().y)
                }
                drawPath(rp, riverColor, style = Stroke(width = 2.2f, cap = StrokeCap.Round))
            }

            fun drawCurvedLeg(
                aLat: Double,
                aLon: Double,
                bLat: Double,
                bLon: Double,
                color: Color,
                strokeWidth: Float,
                dashed: Boolean = false,
                curvature: Float = 0.16f
            ) {
                val p1 = proj(aLat, aLon)
                val p2 = proj(bLat, bLon)
                val dx = p2.x - p1.x
                val dy = p2.y - p1.y
                val dist = hypot(dx, dy)
                if (dist < 1f) return
                val nx = -dy / dist
                val ny = dx / dist
                val off = min(140f, dist * curvature)
                val cx = (p1.x + p2.x) / 2f + nx * off
                val cy = (p1.y + p2.y) / 2f + ny * off
                val curve = Path().apply {
                    moveTo(p1.x, p1.y)
                    quadraticTo(cx, cy, p2.x, p2.y)
                }
                val eff = if (dashed) PathEffect.dashPathEffect(floatArrayOf(12f, 10f)) else null
                drawPath(curve, color, style = Stroke(width = strokeWidth, cap = StrokeCap.Round, pathEffect = eff))
            }

            // 6. Ambient corridors when idle
            if (routes.isEmpty() && !(origin != null && dest != null)) {
                for ((aName, bName, m) in IndiaGeoData.AMBIENT_CORRIDORS) {
                    val a = refLookup[aName] ?: continue
                    val b = refLookup[bName] ?: continue
                    drawCurvedLeg(
                        a.lat.toDouble(), a.lon.toDouble(),
                        b.lat.toDouble(), b.lon.toDouble(),
                        (if (m == "flight") flightColor else railColor).copy(alpha = 0.28f),
                        strokeWidth = 2.2f,
                        dashed = m == "flight",
                        curvature = 0.14f
                    )
                }
            }

            // 7. Radius rings
            val dashRing = PathEffect.dashPathEffect(floatArrayOf(10f, 8f))
            origin?.let { o ->
                val c = proj(o.latitude, o.longitude)
                val r = kmToPx(originRadiusKm, o.latitude)
                drawCircle(originColor.copy(alpha = 0.10f), radius = r, center = c)
                drawCircle(originColor.copy(alpha = 0.50f), radius = r, center = c, style = Stroke(width = 2.2f, pathEffect = dashRing))
            }
            dest?.let { d ->
                val c = proj(d.latitude, d.longitude)
                val r = kmToPx(destRadiusKm, d.latitude)
                drawCircle(destColor.copy(alpha = 0.10f), radius = r, center = c)
                drawCircle(destColor.copy(alpha = 0.50f), radius = r, center = c, style = Stroke(width = 2.2f, pathEffect = dashRing))
            }

            // 8. Excluded hubs dimmed behind labels
            for (hub in excludedOriginHubs + excludedDestHubs) {
                val pt = proj(hub.latitude, hub.longitude)
                drawCircle(mutedColor.copy(alpha = 0.28f), radius = 4f, center = pt)
            }

            // 9. Reference city dots & halo labels
            val labelPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
                color = labelArgb
                textSize = 24f
                typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
            }
            val haloPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
                color = haloArgb
                style = Paint.Style.STROKE
                strokeWidth = 6f
                strokeJoin = Paint.Join.ROUND
                textSize = 24f
                typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
            }
            val rightAligned = setOf("Bengaluru", "Kochi", "Thiruvananthapuram", "Pune", "Goa", "Mangaluru")
            for (city in IndiaGeoData.REFERENCE_CITIES) {
                if (camZoom < 1.6f && city.tier > 2) continue
                if (origin != null && hypot(origin.latitude - city.lat, origin.longitude - city.lon) < 0.25) continue
                if (dest != null && hypot(dest.latitude - city.lat, dest.longitude - city.lon) < 0.25) continue
                val pt = proj(city.lat.toDouble(), city.lon.toDouble())
                if (pt.x < -20f || pt.x > w + 20f || pt.y < -20f || pt.y > h + 20f) continue
                drawCircle(mutedColor.copy(alpha = 0.55f), radius = if (city.tier == 1) 4.5f else 3.2f, center = pt)
                if (city.tier == 1 || camZoom >= 1.9f) {
                    val ar = city.name in rightAligned
                    val align = if (ar) Paint.Align.RIGHT else Paint.Align.LEFT
                    labelPaint.textAlign = align
                    haloPaint.textAlign = align
                    val lx = if (ar) pt.x - 10f else pt.x + 10f
                    val ly = pt.y + 8f
                    drawContext.canvas.nativeCanvas.drawText(city.name, lx, ly, haloPaint)
                    drawContext.canvas.nativeCanvas.drawText(city.name, lx, ly, labelPaint)
                }
            }

            // 10. Included hubs
            for (hub in includedOriginHubs + includedDestHubs) {
                val pt = proj(hub.latitude, hub.longitude)
                val col = if (hub.mode == TransportMode.FLIGHT) flightColor else railColor
                val rad = if (hub.tier == "major" || hub.mode == TransportMode.FLIGHT) 7.5f else 5.5f
                drawCircle(col, radius = rad, center = pt)
                drawCircle(bgElevated, radius = rad, center = pt, style = Stroke(width = 2.2f))
            }

            // 11. Alternative routes dimmed + active route highlighted
            val active = routes.getOrNull(selectedRouteIndex)
            if (routes.isNotEmpty()) {
                routes.take(8).forEachIndexed { idx, r ->
                    if (idx == selectedRouteIndex) return@forEachIndexed
                    val c = (if (r.transitLeg.mode == TransportMode.FLIGHT) flightColor else railColor).copy(alpha = 0.22f)
                    val tx = r.transferHub
                    if (tx != null) {
                        drawCurvedLeg(r.originHub.latitude, r.originHub.longitude, tx.latitude, tx.longitude, c, 2.5f, false, 0.14f)
                        drawCurvedLeg(tx.latitude, tx.longitude, r.destHub.latitude, r.destHub.longitude, c, 2.5f, false, 0.14f)
                    } else {
                        drawCurvedLeg(r.originHub.latitude, r.originHub.longitude, r.destHub.latitude, r.destHub.longitude, c, 2.5f, r.transitLeg.mode == TransportMode.FLIGHT, 0.15f)
                    }
                }
            } else if (origin != null && dest != null) {
                drawCurvedLeg(origin.latitude, origin.longitude, dest.latitude, dest.longitude, railColor, 3.6f, dashed = true, curvature = 0.16f)
            }

            if (active != null && origin != null && dest != null) {
                drawCurvedLeg(origin.latitude, origin.longitude, active.originHub.latitude, active.originHub.longitude, busColor, 4.2f, dashed = true, curvature = 0.08f)
                drawCurvedLeg(active.destHub.latitude, active.destHub.longitude, dest.latitude, dest.longitude, busColor, 4.2f, dashed = true, curvature = 0.08f)
                val mc = if (active.transitLeg.mode == TransportMode.FLIGHT) flightColor else railColor
                val tx = active.transferHub
                if (tx != null) {
                    drawCurvedLeg(active.originHub.latitude, active.originHub.longitude, tx.latitude, tx.longitude, mc, 6.2f, false, 0.16f)
                    drawCurvedLeg(tx.latitude, tx.longitude, active.destHub.latitude, active.destHub.longitude, mc, 6.2f, false, 0.16f)
                    val tPt = proj(tx.latitude, tx.longitude)
                    drawCircle(transferColor.copy(alpha = 0.25f), radius = 16f, center = tPt)
                    drawCircle(transferColor, radius = 9f, center = tPt)
                    drawCircle(Color.White, radius = 9f, center = tPt, style = Stroke(width = 3f))
                } else {
                    drawCurvedLeg(active.originHub.latitude, active.originHub.longitude, active.destHub.latitude, active.destHub.longitude, mc, 6.4f, active.transitLeg.mode == TransportMode.FLIGHT, 0.18f)
                }
            }

            // 12. Origin & Dest beacons with pill labels
            fun drawBeacon(loc: CityLocation?, col: Color, fallback: String) {
                if (loc == null) return
                val pt = proj(loc.latitude, loc.longitude)
                drawCircle(col.copy(alpha = 0.22f), radius = 20f, center = pt)
                drawCircle(col, radius = 10.5f, center = pt)
                drawCircle(Color.White, radius = 10.5f, center = pt, style = Stroke(width = 3.5f))

                val txt = loc.name.ifEmpty { fallback }
                val bp = Paint(Paint.ANTI_ALIAS_FLAG).apply {
                    color = labelArgb
                    textSize = 26f
                    typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
                    textAlign = Paint.Align.CENTER
                }
                val tw = bp.measureText(txt)
                val pillW = tw + 26f
                val pillH = 40f
                val left = pt.x - pillW / 2f
                val top = pt.y - 22f - pillH
                val pillFill = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = bgElevated.toArgb() }
                val pillStroke = Paint(Paint.ANTI_ALIAS_FLAG).apply {
                    color = col.toArgb()
                    style = Paint.Style.STROKE
                    strokeWidth = 3f
                }
                val cv = drawContext.canvas.nativeCanvas
                cv.drawRoundRect(left, top, left + pillW, top + pillH, 12f, 12f, pillFill)
                cv.drawRoundRect(left, top, left + pillW, top + pillH, 12f, 12f, pillStroke)
                cv.drawText(txt, pt.x, top + pillH / 2f + 9f, bp)
            }
            drawBeacon(origin, originColor, "Origin")
            drawBeacon(dest, destColor, "Dest")
        }

        // Top HUD pill
        Surface(
            modifier = Modifier
                .align(Alignment.TopStart)
                .padding(10.dp),
            shape = CircleShape,
            color = bgElevated.copy(alpha = 0.90f),
            tonalElevation = 2.dp,
            border = androidx.compose.foundation.BorderStroke(1.dp, borderCol)
        ) {
            Text(
                corridorText,
                modifier = Modifier.padding(horizontal = 12.dp, vertical = 5.dp),
                fontSize = 11.sp,
                fontWeight = FontWeight.SemiBold,
                color = MaterialTheme.colorScheme.onSurface
            )
        }

        // Zoom / Fit / Reset controls
        Column(
            modifier = Modifier
                .align(Alignment.TopEnd)
                .padding(10.dp),
            verticalArrangement = Arrangement.spacedBy(5.dp)
        ) {
            MapCtrlBtn("+", bgElevated, borderCol) { camZoom = (camZoom * 1.35f).coerceAtMost(10f) }
            MapCtrlBtn("−", bgElevated, borderCol) { camZoom = (camZoom / 1.35f).coerceAtLeast(0.85f) }
            MapCtrlBtn("⤢", bgElevated, borderCol) { fitCorridor() }
            MapCtrlBtn("↺", bgElevated, borderCol) { camLon = defaultLon; camMy = defaultMy; camZoom = 1f }
        }

        // Legend bar
        Surface(
            modifier = Modifier
                .align(Alignment.BottomStart)
                .padding(10.dp),
            shape = CircleShape,
            color = bgElevated.copy(alpha = 0.90f),
            border = androidx.compose.foundation.BorderStroke(1.dp, borderCol)
        ) {
            Row(
                modifier = Modifier.padding(horizontal = 10.dp, vertical = 5.dp),
                horizontalArrangement = Arrangement.spacedBy(9.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                LegendDot("Origin", originColor)
                LegendDot("Dest", destColor)
                LegendDot("Rail", railColor)
                LegendDot("Air", flightColor)
                LegendDot("Via", transferColor)
            }
        }
    }
}

@Composable
private fun MapCtrlBtn(label: String, bg: Color, border: Color, onClick: () -> Unit) {
    Surface(
        onClick = onClick,
        shape = RoundedCornerShape(9.dp),
        color = bg.copy(alpha = 0.92f),
        border = androidx.compose.foundation.BorderStroke(1.dp, border),
        modifier = Modifier.size(32.dp)
    ) {
        Box(contentAlignment = Alignment.Center) {
            Text(label, fontSize = 15.sp, fontWeight = FontWeight.Bold, color = MaterialTheme.colorScheme.onSurface)
        }
    }
}

@Composable
private fun LegendDot(label: String, color: Color) {
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
        Box(modifier = Modifier.size(7.dp).clip(CircleShape).background(color))
        Text(label, fontSize = 10.sp, fontWeight = FontWeight.SemiBold, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}
