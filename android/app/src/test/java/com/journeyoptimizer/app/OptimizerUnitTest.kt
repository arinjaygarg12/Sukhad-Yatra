package com.journeyoptimizer.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.LocalDate

class OptimizerUnitTest {
    @Test
    fun availabilityParserFormatsAvlAndWaitlist() {
        val avl = IrctcParsers.parseAvailability("AVAILABLE-0021")
        assertEquals(AvailabilityType.AVL, avl.statusType)
        assertEquals("AVL - 21", avl.rawLabel)

        val rlwl = IrctcParsers.parseAvailability("RLWL 20")
        assertEquals(AvailabilityType.RLWL, rlwl.statusType)
        assertEquals(20, rlwl.waitlistNumber)

        val regret = IrctcParsers.parseAvailability("REGRET/WL")
        assertEquals(AvailabilityType.REGRET, regret.statusType)

        val compoundRlwl = IrctcParsers.parseAvailability("REGRET/RLWL 13")
        assertEquals(AvailabilityType.RLWL, compoundRlwl.statusType)
        assertEquals(13, compoundRlwl.waitlistNumber)
    }

    @Test
    fun viableAvailabilityEnforcesWlCaps() {
        assertFalse(OptimizerEngine.isViableAvailability(AvailabilityStatus.regret()))
        assertTrue(OptimizerEngine.isViableAvailability(AvailabilityStatus.available(5)))
        assertTrue(OptimizerEngine.isViableAvailability(AvailabilityStatus.waitlist(40, AvailabilityType.GNWL)))
        assertFalse(OptimizerEngine.isViableAvailability(AvailabilityStatus.waitlist(41, AvailabilityType.GNWL)))
        assertTrue(OptimizerEngine.isViableAvailability(AvailabilityStatus.waitlist(19, AvailabilityType.RLWL)))
        assertFalse(OptimizerEngine.isViableAvailability(AvailabilityStatus.waitlist(20, AvailabilityType.RLWL)))
        assertTrue(OptimizerEngine.isViableAvailability(AvailabilityStatus.waitlist(14, AvailabilityType.PQWL)))
        assertFalse(OptimizerEngine.isViableAvailability(AvailabilityStatus.waitlist(15, AvailabilityType.PQWL)))
        assertTrue(OptimizerEngine.isViableAvailability(AvailabilityStatus.waitlist(9, AvailabilityType.TQWL)))
        assertFalse(OptimizerEngine.isViableAvailability(AvailabilityStatus.waitlist(10, AvailabilityType.TQWL)))
    }

    @Test
    fun securityUrlChecksRejectUnsafeSchemes() {
        assertTrue(SecurityUtils.isSafeApiUrl("https://api.example.com"))
        assertTrue(SecurityUtils.isSafeApiUrl("http://10.0.2.2:8000"))
        assertTrue(SecurityUtils.isSafeApiUrl("http://localhost:8000"))
        assertFalse(SecurityUtils.isSafeApiUrl("http://example.com"))
        assertFalse(SecurityUtils.isSafeApiUrl("javascript:alert(1)"))
        assertFalse(SecurityUtils.isSafeApiUrl("file:///etc/passwd"))
        assertTrue(AppUpdater.isSafeHttpsUrl("https://github.com/org/repo/releases"))
        assertFalse(AppUpdater.isSafeHttpsUrl("http://github.com/org/repo/releases"))
    }

    @Test
    fun stationSearchHelpersNormalizeAndMatchTypos() {
        assertEquals("pt dd upadhyaya jn", AssetCatalog.normalizeSearchText("PT. DD Upadhyaya-Jn"))
        assertTrue(AssetCatalog.similarityRatio("lucnow", "lucknow") >= 0.72)
        assertTrue(AssetCatalog.similarityRatio("darbanga", "darbhanga") >= 0.72)
    }

    @Test
    fun envConfigParsesBundledEnvKeys() {
        val env = EnvConfig.parse(
            """
            DEFAULT_ORIGIN_CITY=Kanpur
            DEFAULT_DESTINATION_CITY=Kota
            IRCTC_DEV_API_KEY=sample_key_123
            """.trimIndent()
        )
        assertEquals("Kanpur", env.defaultOriginCity)
        assertEquals("Kota", env.defaultDestinationCity)
        assertEquals("sample_key_123", env.irctcDevApiKey)
    }
}
