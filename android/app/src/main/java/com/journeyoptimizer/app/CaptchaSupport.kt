package com.journeyoptimizer.app

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas as AndroidCanvas
import android.graphics.Color as AndroidColor
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.Shader
import android.graphics.Typeface
import android.util.Base64
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.delay
import java.io.ByteArrayOutputStream
import java.security.SecureRandom
import kotlin.math.PI
import kotlin.math.sin

object LocalCaptchaGenerator {
    private const val ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    private val rng = SecureRandom()
    private val inkColors = intArrayOf(
        AndroidColor.rgb(12, 74, 68),
        AndroidColor.rgb(15, 62, 118),
        AndroidColor.rgb(67, 42, 118),
        AndroidColor.rgb(118, 42, 58),
        AndroidColor.rgb(22, 68, 42)
    )

    fun generate(length: Int = 6): CaptchaChallenge {
        val code = buildString {
            repeat(length) { append(ALPHABET[rng.nextInt(ALPHABET.length)]) }
        }
        val width = 384
        val height = 120
        val bmp = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
        val canvas = AndroidCanvas(bmp)

        val bgPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            shader = LinearGradient(
                0f, 0f, width.toFloat(), height.toFloat(),
                AndroidColor.rgb(232 + rng.nextInt(14), 240 + rng.nextInt(10), 236 + rng.nextInt(12)),
                AndroidColor.rgb(212 + rng.nextInt(18), 226 + rng.nextInt(14), 230 + rng.nextInt(14)),
                Shader.TileMode.CLAMP
            )
        }
        canvas.drawRect(0f, 0f, width.toFloat(), height.toFloat(), bgPaint)

        val noisePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            style = Paint.Style.STROKE
            strokeWidth = 2.5f
            alpha = 110
        }
        repeat(5) {
            noisePaint.color = AndroidColor.rgb(145 + rng.nextInt(55), 165 + rng.nextInt(45), 170 + rng.nextInt(45))
            val amp = 10f + rng.nextFloat() * 14f
            val freq = 0.018f + rng.nextFloat() * 0.025f
            val phase = rng.nextFloat() * (2f * PI.toFloat())
            val baseY = 24f + rng.nextFloat() * (height - 48f)
            var px = 0f
            var py = baseY + sin(phase) * amp
            var x = 8f
            while (x <= width) {
                val ny = baseY + sin(x * freq + phase) * amp
                canvas.drawLine(px, py, x, ny, noisePaint)
                px = x; py = ny; x += 8f
            }
        }

        val textPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
            textAlign = Paint.Align.CENTER
        }
        val slotW = (width - 48f) / length
        code.forEachIndexed { idx, ch ->
            textPaint.color = inkColors[rng.nextInt(inkColors.size)]
            textPaint.textSize = 54f + rng.nextFloat() * 14f
            textPaint.textSkewX = -0.18f + rng.nextFloat() * 0.36f
            val cx = 24f + slotW * (idx + 0.5f) + (-5f + rng.nextFloat() * 10f)
            val cy = height * 0.62f + (-10f + rng.nextFloat() * 20f)
            val angle = -16f + rng.nextFloat() * 32f
            canvas.save()
            canvas.rotate(angle, cx, cy)
            canvas.drawText(ch.toString(), cx, cy, textPaint)
            canvas.restore()
        }

        val dotPaint = Paint().apply { style = Paint.Style.FILL }
        repeat(160) {
            dotPaint.color = if (rng.nextBoolean()) {
                AndroidColor.argb(120, 110 + rng.nextInt(50), 125 + rng.nextInt(50), 120 + rng.nextInt(50))
            } else {
                AndroidColor.argb(140, 240, 245, 243)
            }
            canvas.drawCircle(rng.nextFloat() * width, rng.nextFloat() * height, 1.5f + rng.nextFloat() * 1.5f, dotPaint)
        }

        val out = ByteArrayOutputStream()
        bmp.compress(Bitmap.CompressFormat.PNG, 90, out)
        bmp.recycle()
        return CaptchaChallenge(
            captchaId = "local-${rng.nextLong()}",
            imageBase64 = Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP),
            expiresInSeconds = 300,
            length = length,
            isLocal = true,
            localCode = code
        )
    }
}

@Composable
fun CaptchaVerifyDialog(
    challenge: CaptchaChallenge?,
    isLoading: Boolean,
    isVerifying: Boolean,
    errorText: String,
    accentColor: Color,
    accentFgColor: Color,
    mutedColor: Color,
    errorBg: Color,
    errorFg: Color,
    borderColor: Color,
    onRefresh: () -> Unit,
    onSubmit: (String) -> Unit,
    onDismiss: () -> Unit
) {
    var answer by remember(challenge?.captchaId) { mutableStateOf("") }
    var secondsLeft by remember(challenge?.captchaId) { mutableIntStateOf(challenge?.expiresInSeconds ?: 300) }

    LaunchedEffect(challenge?.captchaId) {
        if (challenge == null) return@LaunchedEffect
        secondsLeft = challenge.expiresInSeconds
        while (secondsLeft > 0) {
            delay(1000L)
            secondsLeft--
        }
    }

    val decodedBitmap = remember(challenge?.imageBase64) {
        challenge?.imageBase64?.takeIf { it.isNotEmpty() }?.let { b64 ->
            runCatching {
                val bytes = Base64.decode(b64, Base64.DEFAULT)
                BitmapFactory.decodeByteArray(bytes, 0, bytes.size)?.asImageBitmap()
            }.getOrNull()
        }
    }

    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Security Verification", fontWeight = FontWeight.Bold) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text(
                    "Enter the characters shown below to run route searches. One verification unlocks multiple searches.",
                    fontSize = 12.sp,
                    color = mutedColor
                )
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    Surface(
                        shape = RoundedCornerShape(10.dp),
                        border = BorderStroke(1.dp, borderColor),
                        modifier = Modifier.weight(1f).height(68.dp)
                    ) {
                        Box(contentAlignment = Alignment.Center, modifier = Modifier.fillMaxSize()) {
                            when {
                                isLoading -> CircularProgressIndicator(modifier = Modifier.size(22.dp), strokeWidth = 2.dp, color = accentColor)
                                decodedBitmap != null -> Image(
                                    bitmap = decodedBitmap,
                                    contentDescription = "CAPTCHA challenge image",
                                    contentScale = ContentScale.FillBounds,
                                    modifier = Modifier.fillMaxSize().clip(RoundedCornerShape(10.dp))
                                )
                                else -> Text("Tap ↻ to load", fontSize = 11.sp, color = mutedColor)
                            }
                        }
                    }
                    Surface(
                        onClick = onRefresh,
                        shape = RoundedCornerShape(10.dp),
                        border = BorderStroke(1.dp, borderColor),
                        modifier = Modifier.size(48.dp)
                    ) {
                        Box(contentAlignment = Alignment.Center) {
                            Text("↻", fontSize = 20.sp, fontWeight = FontWeight.Bold, color = accentColor)
                        }
                    }
                }
                Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    Text(
                        if (secondsLeft > 0) "Expires in %d:%02d".format(secondsLeft / 60, secondsLeft % 60)
                        else "Expired — tap ↻",
                        fontSize = 11.sp,
                        color = mutedColor
                    )
                    Text("Case-insensitive", fontSize = 11.sp, color = mutedColor)
                }
                OutlinedTextField(
                    value = answer,
                    onValueChange = { if (it.length <= 8) answer = it.uppercase() },
                    placeholder = { Text("Enter 6 characters", textAlign = TextAlign.Center, modifier = Modifier.fillMaxWidth()) },
                    singleLine = true,
                    textStyle = LocalTextStyle.current.copy(
                        fontFamily = FontFamily.Monospace,
                        fontSize = 18.sp,
                        fontWeight = FontWeight.Bold,
                        textAlign = TextAlign.Center,
                        letterSpacing = 4.sp
                    ),
                    shape = RoundedCornerShape(10.dp),
                    modifier = Modifier.fillMaxWidth()
                )
                if (errorText.isNotEmpty()) {
                    Surface(
                        shape = RoundedCornerShape(8.dp),
                        color = errorBg,
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Text(errorText, color = errorFg, fontSize = 11.5.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.padding(8.dp))
                    }
                }
            }
        },
        confirmButton = {
            Button(
                onClick = { onSubmit(answer.trim().uppercase()) },
                enabled = !isLoading && !isVerifying && answer.isNotBlank() && challenge != null,
                colors = ButtonDefaults.buttonColors(containerColor = accentColor, contentColor = accentFgColor)
            ) {
                if (isVerifying) {
                    CircularProgressIndicator(modifier = Modifier.size(14.dp), strokeWidth = 2.dp, color = accentFgColor)
                    Spacer(Modifier.width(6.dp))
                }
                Text("Verify & Search")
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) { Text("Cancel") }
        }
    )
}
