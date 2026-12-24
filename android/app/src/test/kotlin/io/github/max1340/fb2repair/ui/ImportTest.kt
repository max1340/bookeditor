package io.github.max1340.fb2repair.ui

import io.github.max1340.fb2repair.data.bookKind
import io.github.max1340.fb2repair.data.copyName
import io.github.max1340.fb2repair.data.plainName
import org.junit.Assert.assertEquals
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.io.File
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

class ImportTest {
    private fun kind(bytes: ByteArray): String {
        val file = File.createTempFile("book", "")
        try {
            file.writeBytes(bytes)
            return bookKind(file)
        } finally {
            file.delete()
        }
    }

    private fun zip(name: String, body: String): ByteArray = ByteArrayOutputStream().also { out ->
        ZipOutputStream(out).use { zip ->
            zip.setMethod(ZipOutputStream.STORED)
            val bytes = body.toByteArray()
            zip.putNextEntry(ZipEntry(name).apply {
                size = bytes.size.toLong()
                crc = java.util.zip.CRC32().apply { update(bytes) }.value
            })
            zip.write(bytes)
        }
    }.toByteArray()

    @Test
    fun `book without an extension is recognised by its content`() {
        val xml = """<?xml version="1.0"?><FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">"""
        assertEquals("fb2", kind(xml.toByteArray()))
        assertEquals("fb2", kind(xml.toByteArray(Charsets.UTF_16)))
        assertEquals("epub", kind(zip("mimetype", "application/epub+zip")))
        assertEquals("zip", kind(zip("book.fb2", xml)))
    }

    @Test
    fun `copy is named after the book`() {
        val file = File("Песок_fixed.epub")
        assertEquals("Хью Хауи - Песок.epub", copyName("Хью Хауи", "Песок", file))
        assertEquals("Что делать.epub", copyName("", "Что: делать?", file))
        assertEquals("Песок_fixed.epub", copyName(" ", "", file))
        assertEquals("book.epub", copyName("", "???", file))
    }

    @Test
    fun `number added by the file manager is ignored`() {
        assertEquals("Песок.fb2", plainName("Песок (1).fb2"))
        assertEquals("Песок.fb2", plainName("Песок.fb2"))
        assertEquals("1984 (роман).fb2", plainName("1984 (роман).fb2"))
    }

    @Test
    fun `anything else is left to the engine`() {
        assertEquals("", kind("<html><body>FictionBook</body></html>".toByteArray()))
        assertEquals("", kind(ByteArray(0)))
    }
}
