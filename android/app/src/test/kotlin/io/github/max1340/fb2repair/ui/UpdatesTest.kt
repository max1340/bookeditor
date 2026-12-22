package io.github.max1340.fb2repair.ui

import io.github.max1340.fb2repair.data.checksum
import io.github.max1340.fb2repair.data.newerVersion
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class UpdatesTest {

    private val refs = listOf("refs/tags/android-v0.2.0", "refs/tags/android-v0.10.0", "refs/tags/android-v0.9.3")

    @Test
    fun `newest version is chosen by numbers, not by letters`() {
        assertEquals("0.10.0", newerVersion(refs, "0.1.0"))
    }

    @Test
    fun `nothing is offered to the latest or a newer version`() {
        assertNull(newerVersion(refs, "0.10.0"))
        assertNull(newerVersion(refs, "1.0.0"))
        assertNull(newerVersion(emptyList(), "0.1.0"))
    }

    @Test
    fun `checksum is taken for the exact file`() {
        val sum = "AB".repeat(32)
        val sums = "${"0".repeat(64)}  other.apk\r\n$sum  app.apk\n"
        assertEquals(sum.lowercase(), checksum(sums, "app.apk"))
        assertEquals(sum.lowercase(), checksum("$sum *app.apk", "app.apk"))
        assertNull(checksum(sums, "missing.apk"))
        assertNull(checksum("not found  app.apk", "app.apk"))
    }

    @Test
    fun `windows releases and unfinished tags are ignored`() {
        assertNull(newerVersion(listOf("refs/tags/v2.23.2", "refs/tags/android-v1.0.0-test"), "0.1.0"))
    }
}