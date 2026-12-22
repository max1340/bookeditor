package io.github.max1340.fb2repair.ui

import io.github.max1340.fb2repair.data.Block
import io.github.max1340.fb2repair.data.BookText
import io.github.max1340.fb2repair.data.Heading
import io.github.max1340.fb2repair.data.Line
import io.github.max1340.fb2repair.data.Place
import io.github.max1340.fb2repair.data.Spot
import io.github.max1340.fb2repair.ui.reader.Page
import io.github.max1340.fb2repair.ui.reader.Piece
import io.github.max1340.fb2repair.ui.reader.Position
import io.github.max1340.fb2repair.ui.reader.Typesetter
import io.github.max1340.fb2repair.ui.reader.paginate
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ReaderLogicTest {

    /** Строка высотой 10 и длиной 5 символов. */
    private class Lines(
        override val block: Int, override val lines: Int, override val before: Int = 0, override val after: Int = 0,
        override val heading: Boolean = false, override val blank: Boolean = false, private val tall: Int = 10,
    ) : Piece {
        override fun top(line: Int) = line * tall
        override fun start(line: Int) = line * 5
    }

    private fun Page.shape() = slices.map { "${it.piece.block}:${it.from}-${it.to}@${it.y}" }

    private fun book(vararg texts: String, contents: List<Heading> = emptyList(), starts: List<Int> = listOf(0), main: Int = texts.size, language: String = "ru") =
        BookText("", language, texts.map { Block("p", it) }, starts, contents, main = main)

    @Test
    fun `text flows from page to page without gaps`() {
        val pages = paginate(listOf(Lines(0, 7), Lines(1, 6)), 50)
        assertEquals(listOf(listOf("0:0-5@0"), listOf("0:5-7@0", "1:0-3@20"), listOf("1:3-6@0")), pages.map { it.shape() })
        assertEquals(Place(0, 25), pages[1].start)
        for ((a, b) in pages.zipWithNext()) assertEquals(a.end, b.start)
        assertEquals(Place(2), pages.last().end)
    }

    @Test
    fun `single lines are not left behind`() {
        // Первая строка абзаца не остаётся внизу одна.
        assertEquals(listOf("0:0-4@0"), paginate(listOf(Lines(0, 4), Lines(1, 5)), 50).first().shape())
        // Последняя не уходит одна на следующую страницу.
        assertEquals(listOf("0:0-4@0"), paginate(listOf(Lines(0, 6)), 50).first().shape())
    }

    @Test
    fun `heading stays with its text`() {
        val pages = paginate(listOf(Lines(0, 3), Lines(1, 1, before = 5, after = 5, heading = true), Lines(2, 4)), 50)
        assertEquals(listOf(listOf("0:0-3@0"), listOf("1:0-1@0", "2:0-2@15")), pages.take(2).map { it.shape() })
    }

    @Test
    fun `spaces between blocks do not add up and vanish at the top`() {
        val pages = paginate(listOf(Lines(0, 1, after = 8), Lines(1, 0, before = 10, blank = true), Lines(2, 1, before = 6), Lines(3, 0, before = 10, blank = true)), 30)
        assertEquals(listOf(listOf("0:0-1@0", "2:0-1@20")), pages.map { it.shape() })
        assertEquals(listOf("1:0-1@0"), paginate(listOf(Lines(0, 0, before = 9, blank = true), Lines(1, 1, before = 7)), 30).single().shape())
    }

    @Test
    fun `block taller than the page does not hang the layout`() {
        assertEquals(2, paginate(listOf(Lines(0, 2, tall = 90)), 50).size)
        assertEquals(1, paginate(emptyList(), 50).size)
        assertEquals(2, paginate(listOf(Lines(0, 3, heading = true), Lines(1, 3, heading = true)), 40).size)
    }

    @Test
    fun `share and place are inverse and notes do not count`() {
        val text = book("a".repeat(99), "b".repeat(99), "сноска", main = 2)
        assertEquals(0f, text.share(Place(0)), 0f)
        assertEquals(0.5f, text.share(Place(1)), 0.001f)
        assertEquals(1f, text.share(Place(2)), 0f)
        assertEquals(1f, text.share(Place(3)), 0f)
        assertEquals(Place(1), text.placeAt(text.share(Place(1))))
        assertEquals(0, text.placeAt(0f).block)
        assertEquals(1, text.placeAt(1f).block)
    }

    @Test
    fun `chapter and part of a place`() {
        val text = book("1", "2", "3", "4", contents = listOf(Heading("Два", 0, 2), Heading("Раз", 0, 1)), starts = listOf(0, 2))
        assertNull(text.headingAt(0))
        assertEquals(listOf("Раз", "Два", "Два"), (1..3).map { text.headingAt(it)?.title })
        assertEquals(listOf(0, 0, 1, 1), (0..3).map(text::partOf))
        assertEquals(2..3, text.part(1))
        assertEquals(Place(3), text.fit(Place(40, 7)))
        assertEquals(Place(1, 1), text.fit(Place(1, 7)))
    }

    @Test
    fun `search ignores case and yo and keeps the place`() {
        val text = book("Ещё одна строка", "и ЕЩЕ одна, " + "слово ".repeat(40) + "конец", "\u00a0")
        val found = text.search("еще одна")
        assertEquals(listOf(Place(0, 0), Place(1, 2)), found.map { it.place })
        assertEquals("ЕЩЕ одна", found[1].match)
        assertTrue(found[1].after.endsWith("слово…"))
        assertTrue(text.search("е").isEmpty())
    }

    @Test
    fun `return is offered until a few pages are read`() {
        val at = Position(book("1", "2", "3", "4", "5", "6"), Place(0))
        at.go(Place(3))
        assertEquals(Place(0), at.origin)
        at.go(Place(1))
        assertEquals(Place(0), at.origin)
        at.back()
        assertEquals(Place(0) to null, at.place to at.origin)
        at.go(Place(1))
        listOf(2, 3, 4, 5).forEach { at.move(Place(it)) }
        assertNull(at.origin)
    }

    @Test
    fun `hyphenation follows the letters and not a wrong label`() {
        assertEquals("ru", Typesetter.languageOf(book("Он вышел на улицу", language = "en")))
        assertEquals("uk", Typesetter.languageOf(book("Він вийшов", language = "uk")))
        assertEquals("en", Typesetter.languageOf(book("He went out", language = "ru")))
        assertEquals("de", Typesetter.languageOf(book("Er ging hinaus", language = "de-DE")))
    }

    private fun spot(id: String, block: Int, start: Int) = Spot(id, block, block, listOf(start until start + 3))

    @Test
    fun `next edit goes round the book`() {
        val text = book("один два", "три", "четыре")
        val spots = listOf(spot("a", 0, 5), spot("b", 0, 9), spot("c", 2, 0))
        assertEquals("a", text.next(spots, Place(0))?.edit)
        assertEquals("b", text.next(spots, Place(0, 6))?.edit)
        assertEquals("c", text.next(spots, Place(1))?.edit)
        assertEquals("a", text.next(spots, Place(2, 1))?.edit)
        assertNull(text.next(emptyList(), Place(0)))
    }

    @Test
    fun `paragraph is found inside its block`() {
        val heading = Block("h", "Глава 1\nДолина", lines = listOf(Line(-1, 0), Line(4, 8)))
        val text = BookText("", "ru", listOf(heading, Block("p", "Текст")), listOf(0), emptyList())
        assertEquals(-1, text.paragraphAt(Place(0, 3)))
        assertEquals(4, text.paragraphAt(Place(0, 8)))
        assertEquals(-1, text.paragraphAt(Place(1)))
        assertEquals(Place(0, 0) to 7, text.whole(Place(0, 3)).let { it.place to it.length })
        assertEquals(Place(0, 8) to 6, text.whole(Place(0, 10)).let { it.place to it.length })
        assertEquals(5, text.whole(Place(1, 2)).length)
    }

    @Test
    fun `place survives a corrected text`() {
        val at = Position(book("один", "два три", "четыре"), Place(0))
        at.go(Place(1, 6))
        at.end = Place(3)
        val next = at.on(book("один", "два", "четыре"))
        assertEquals(Place(1, 3), next.place)
        assertEquals(Place(3), next.end)
        assertEquals(at.jumps, next.jumps)
        next.back()
        assertEquals(Place(0), next.place)
    }
}
