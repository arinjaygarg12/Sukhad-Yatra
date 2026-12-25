package com.journeyoptimizer.app

import android.content.Context
import android.content.Intent
import android.net.Uri
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URI
import java.net.URL

data class UpdateInfo(
    val version: String,
    val apkUrl: String,
    val releaseUrl: String,
    val releaseNotes: String
)

object AppUpdater {
    fun currentVersionName(context: Context): String {
        return runCatching {
            context.packageManager.getPackageInfo(context.packageName, 0).versionName ?: "0.0.0"
        }.getOrDefault("0.0.0")
    }

    /** Return true if [latest] is strictly newer than [current] (e.g. "1.0.1" > "1.0.0"). */
    fun isNewerVersion(latest: String, current: String): Boolean {
        fun parts(v: String): List<Int> =
            v.trim().removePrefix("v").removePrefix("V")
                .substringBefore('-')
                .split('.')
                .map { it.toIntOrNull() ?: 0 }

        val l = parts(latest)
        val c = parts(current)
        val maxLen = maxOf(l.size, c.size)
        for (i in 0 until maxLen) {
            val lv = l.getOrElse(i) { 0 }
            val cv = c.getOrElse(i) { 0 }
            if (lv != cv) return lv > cv
        }
        return false
    }

    private val REPO_RE = Regex("^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    private const val MAX_RESPONSE_BYTES = 512_000

    fun isSafeHttpsUrl(url: String): Boolean {
        val target = url.trim()
        return runCatching {
            val uri = URI(target)
            uri.scheme?.equals("https", ignoreCase = true) == true && !uri.host.isNullOrBlank()
        }.getOrDefault(false)
    }

    /** Check GitHub Releases API for a newer APK asset. Returns null if up-to-date or unreachable. */
    fun checkForUpdate(context: Context, githubRepo: String): UpdateInfo? {
        val repo = githubRepo.trim().trim('/')
        if (repo.isEmpty() || !REPO_RE.matches(repo)) return null

        val conn = (URL("https://api.github.com/repos/$repo/releases/latest").openConnection() as HttpURLConnection).apply {
            requestMethod = "GET"
            connectTimeout = 10_000
            readTimeout = 10_000
            setRequestProperty("Accept", "application/vnd.github+json")
            setRequestProperty("User-Agent", "JourneyOptimizer-Android")
        }
        return try {
            if (conn.responseCode !in 200..299) return null
            val bytes = conn.inputStream.use { input ->
                val out = java.io.ByteArrayOutputStream()
                val buf = ByteArray(4096)
                var total = 0
                while (true) {
                    val n = input.read(buf)
                    if (n <= 0) break
                    total += n
                    if (total > MAX_RESPONSE_BYTES) return null
                    out.write(buf, 0, n)
                }
                out.toByteArray()
            }
            val body = String(bytes, Charsets.UTF_8)
            val json = JSONObject(body)
            val tag = json.optString("tag_name").trim()
            if (tag.isEmpty()) return null
            val current = currentVersionName(context)
            if (!isNewerVersion(tag, current)) return null

            val releaseUrl = json.optString("html_url").trim().takeIf { isSafeHttpsUrl(it) }.orEmpty()
            val assets = json.optJSONArray("assets")
            var apkUrl = ""
            if (assets != null) {
                for (i in 0 until assets.length()) {
                    val asset = assets.optJSONObject(i) ?: continue
                    val name = asset.optString("name")
                    val dlUrl = asset.optString("browser_download_url").trim()
                    if (name.endsWith(".apk", ignoreCase = true) && isSafeHttpsUrl(dlUrl)) {
                        apkUrl = dlUrl
                        break
                    }
                }
            }
            if (apkUrl.isEmpty() && releaseUrl.isEmpty()) return null

            UpdateInfo(
                version = tag.removePrefix("v").removePrefix("V"),
                apkUrl = apkUrl,
                releaseUrl = releaseUrl.ifEmpty { apkUrl },
                releaseNotes = json.optString("body").trim()
            )
        } catch (_: Exception) {
            null
        } finally {
            conn.disconnect()
        }
    }

    /** Open the APK download or GitHub Release page in the system browser (HTTPS only). */
    fun openInBrowser(context: Context, url: String) {
        val target = url.trim()
        if (!isSafeHttpsUrl(target)) return
        val intent = Intent(Intent.ACTION_VIEW, Uri.parse(target)).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        runCatching { context.startActivity(intent) }
    }
}
