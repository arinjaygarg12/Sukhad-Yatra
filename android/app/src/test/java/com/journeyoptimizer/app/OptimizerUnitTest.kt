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
        assertTrue(OptimizerEngine.isViableAvailability(AvailabilityStatus.waitlist(60, AvailabilityType.GNWL)))
        assertFalse(OptimizerEngine.isViableAvailability(AvailabilityStatus.waitlist(61, AvailabilityType.GNWL)))
        assertTrue(OptimizerEngine.isViableAvailability(AvailabilityStatus.waitlist(29, AvailabilityType.RLWL)))
        assertFalse(OptimizerEngine.isViableAvailability(AvailabilityStatus.waitlist(30, AvailabilityType.RLWL)))
        assertTrue(OptimizerEngine.isViableAvailability(AvailabilityStatus.waitlist(22, AvailabilityType.PQWL)))
        assertFalse(OptimizerEngine.isViableAvailability(AvailabilityStatus.waitlist(23, AvailabilityType.PQWL)))
        assertTrue(OptimizerEngine.isViableAvailability(AvailabilityStatus.waitlist(14, AvailabilityType.TQWL)))
        assertFalse(OptimizerEngine.isViableAvailability(AvailabilityStatus.waitlist(15, AvailabilityType.TQWL)))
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
