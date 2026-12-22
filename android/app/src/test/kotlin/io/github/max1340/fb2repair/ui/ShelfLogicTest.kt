package io.github.max1340.fb2repair.ui

import io.github.max1340.fb2repair.data.Book
import io.github.max1340.fb2repair.data.OutputChoice
import io.github.max1340.fb2repair.data.newTerms
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ShelfLogicTest {

    private fun book(format: String, draft: Boolean = false, unsaved: Boolean = false, status: String = "done") = Book(
        id = "1", title = "Нос", author = "Гоголь", group = "Гоголь", cover = "", format = format, language = "ru",
        status = status, draft = draft, unsaved = unsaved, missing = false, edits = 0, pending = 0, sourcePath = "", outputPath = "",
        sourceKept = true, updatedAt = 0,
    )

    @Test
    fun `epub stays epub unless another format is chosen`() {
        assertEquals(listOf("EPUB", "FB2", "FB2"), listOf("EPUB", "FB2", "DOCX").map(OutputChoice.Source::of))
        assertEquals("EPUB", OutputChoice.Source.of("epub"))
        assertEquals("FB2", OutputChoice.Fb2.of("EPUB"))
        assertEquals("EPUB", OutputChoice.Epub.of("FB2"))
    }

    @Test
    fun `book is offered in its own format first`() {
        assertEquals(listOf("EPUB", "FB2"), book("EPUB").formats)
        assertEquals(listOf("FB2", "EPUB"), book("FB2").formats)
        assertEquals(listOf("AZW3"), book("AZW3").formats)
    }

    @Test
    fun `only finished books with something to write can be saved`() {
        assertTrue(book("FB2", draft = true).canSave)
        assertTrue(book("FB2", unsaved = true).canSave)
        assertFalse(book("FB2").canSave)
        assertFalse(book("FB2", draft = true, status = "stopped").canSave)
    }

    @Test
    fun `several words are added at once without repeats`() {
        assertEquals(listOf("Седой Клык", "Зона"), newTerms(" велес, Седой   Клык;Зона, зона,, ", listOf("Велес")))
        assertEquals(emptyList<String>(), newTerms(" , ", emptyList()))
    }

    @Test
    fun `sums keep two digits`() =
        assertEquals(listOf("$0", "$12", "$0.50", "$1.25", "$0.019"), listOf(0.0, 12.0, 0.5, 1.25, 0.019).map(::money))

    @Test
    fun `touch picks the bar under the finger`() {
        assertEquals(listOf(0, 0, 6, 6, 0), listOf(0f, 99f, 650f, 900f, -5f).map { barAt(it, 700, 7) })
    }
}
