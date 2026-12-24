package com.journeyoptimizer.app

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import kotlin.math.ceil

class ApiDiskCache(context: Context) :
    SQLiteOpenHelper(context.applicationContext, "api_cache.db", null, 1) {

    private val lock = Any()

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL(
            """
            CREATE TABLE IF NOT EXISTS api_cache (
                cache_key TEXT PRIMARY KEY,
                payload_json TEXT NOT NULL,
                expires_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """.trimIndent()
        )
        db.execSQL(
            """
            CREATE TABLE IF NOT EXISTS rate_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                provider TEXT NOT NULL,
                called_at REAL NOT NULL
            )
            """.trimIndent()
        )
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_rate_provider_time ON rate_log(provider, called_at)")
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) = Unit

    fun getString(key: String): String? = synchronized(lock) {
        val nowSec = System.currentTimeMillis() / 1000.0
        readableDatabase.rawQuery(
            "SELECT payload_json, expires_at FROM api_cache WHERE cache_key = ?",
            arrayOf(key)
        ).use { cursor ->
            if (!cursor.moveToFirst()) return null
            val payload = cursor.getString(0)
            val expiresAt = cursor.getDouble(1)
            if (expiresAt > 0.0 && expiresAt < nowSec) {
                writableDatabase.delete("api_cache", "cache_key = ?", arrayOf(key))
                return null
            }
            return payload
        }
    }

    fun putString(key: String, payloadJson: String, ttlSeconds: Double) = synchronized(lock) {
        val nowSec = System.currentTimeMillis() / 1000.0
        val expiresAt = if (ttlSeconds > 0.0) nowSec + ttlSeconds else 0.0
        val values = ContentValues().apply {
            put("cache_key", key)
            put("payload_json", payloadJson)
            put("expires_at", expiresAt)
            put("updated_at", nowSec)
        }
        writableDatabase.insertWithOnConflict("api_cache", null, values, SQLiteDatabase.CONFLICT_REPLACE)
    }

    fun remainingRateBudget(
        provider: String,
        maxPerWindow: Int,
        windowSeconds: Double = 62.0
    ): Pair<Int, Int> = synchronized(lock) {
        if (maxPerWindow <= 0) return Pair(999_999, 0)
        val nowSec = System.currentTimeMillis() / 1000.0
        val cutoff = nowSec - windowSeconds
        val db = writableDatabase
        db.delete("rate_log", "provider = ? AND called_at < ?", arrayOf(provider, cutoff.toString()))

        val times = mutableListOf<Double>()
        db.rawQuery(
            "SELECT called_at FROM rate_log WHERE provider = ? ORDER BY called_at ASC",
            arrayOf(provider)
        ).use { cursor ->
            while (cursor.moveToNext()) {
                times.add(cursor.getDouble(0))
            }
        }
        val remaining = maxOf(0, maxPerWindow - times.size)
        if (remaining > 0 || times.isEmpty()) return Pair(remaining, 0)
        val oldest = times.first()
        val waitSec = maxOf(1, ceil((oldest + windowSeconds) - nowSec).toInt())
        return Pair(0, waitSec)
    }

    fun recordRateCall(provider: String) = synchronized(lock) {
        val nowSec = System.currentTimeMillis() / 1000.0
        val values = ContentValues().apply {
            put("provider", provider)
            put("called_at", nowSec)
        }
        writableDatabase.insert("rate_log", null, values)
    }
}
