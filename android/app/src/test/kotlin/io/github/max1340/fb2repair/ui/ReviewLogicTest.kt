package io.github.max1340.fb2repair.ui

import io.github.max1340.fb2repair.data.Change.Added
import io.github.max1340.fb2repair.data.Change.Removed
import io.github.max1340.fb2repair.data.Change.Same
import io.github.max1340.fb2repair.data.Decision
import io.github.max1340.fb2repair.data.Edit
import io.github.max1340.fb2repair.data.Part
import io.github.max1340.fb2repair.data.ReviewSession
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

class ReviewLogicTest {

    private fun edit(id: String, decision: Decision, old: String, new: String, locked: Boolean = false) = Edit(
        id, "proofread", "typo", "Опечатка", "Глава 1", decision, locked,
        listOf(Part(Same, "по "), Part(Removed, old), Part(Added, new), Part(Same, " в тёмный лес")),
    )

    private val edits = listOf(
        edit("a", Decision.Pending, "дарога", "дорога"),
        edit("b", Decision.Accepted, "мосту", "мосту,"),
        edit("c", Decision.Rejected, "дарожка", "дорожка"),
        edit("d", Decision.Pending, "Глава", "Глава", locked = true),
    )

    @Test
    fun `edits are split by tabs and found by words`() {
        assertEquals(listOf("a"), findEdits(edits, EditShelf.Disputed, "").map { it.id })
        assertEquals(listOf("c"), findEdits(edits, EditShelf.Rejected, "").map { it.id })
        assertEquals(4, findEdits(edits, EditShelf.All, " ").size)
        assertEquals(listOf("a"), findEdits(edits, EditShelf.All, "ДОРОГА темный").map { it.id })
        assertTrue(findEdits(edits, EditShelf.Rejected, "дорога").isEmpty())
    }

    @Test
    fun `sides read as whole sentences`() {
        assertEquals("по дарога в тёмный лес", edits[0].side(Removed))
        assertEquals("по дорога в тёмный лес", edits[0].side(Added))
    }

    @Test
    fun `long text around an edit is cut at words`() {
        val parts = listOf(
            Part(Same, "начало очень длинного абзаца перед "), Part(Removed, "а"),
            Part(Same, "середина ".repeat(8)), Part(Added, "б\nв"), Part(Same, " после правки ещё много слов"),
        )
        assertEquals(
            listOf("…абзаца перед ", "а", "середина…середина ", "б в", " после правки…"),
            compact(parts, 14).map { it.text },
        )
        val whole = listOf(Part(Same, "только общий текст без единой правки"))
        assertEquals(whole, compact(whole, 5))
    }

    @Test
    fun `review goes in order and returns by undo`() {
        var s = ReviewSession(listOf("1", "2", "3", "4"))
        assertEquals("1", s.current)
        s = s.step(listOf("1", "3"), Decision.Accepted)  // «Принять похожие» забирает правки вперёд
        assertEquals("2", s.current)
        s = s.step(listOf("2"), null)
        assertEquals("4", s.current)
        assertEquals(listOf("2"), s.skipped)
        s = s.step(listOf("4"), Decision.Rejected)
        assertNull(s.current)
        assertEquals(listOf(2, 1, 4), listOf(s.count(Decision.Accepted), s.count(Decision.Rejected), s.done))
        s = s.undone().undone().undone()
        assertEquals("1", s.current)
        assertTrue(s.skipped.isEmpty())
    }

    @Test
    fun `rewritten paragraph solves all its edits in one step`() {
        val start = ReviewSession(listOf("1", "2", "3"))
        val s = start.rewrite(mapOf("1" to Decision.Accepted, "3" to Decision.Rejected, "other" to Decision.Accepted), "m1")
        assertEquals("2", s.current)
        assertEquals(ReviewSession.Step(listOf("1", "3"), Decision.Accepted, "m1"), s.log.single())
        assertEquals(listOf(1, 0, 0), listOf(s.rewritten, s.count(Decision.Accepted), s.count(Decision.Rejected)))
        assertEquals(start, s.undone())
        assertSame(start, start.rewrite(mapOf("other" to Decision.Accepted), "m2"))
        assertEquals(1, start.rewrite(mapOf("2" to Decision.Rejected), "").count(Decision.Rejected))
    }

    @Test
    fun `second tap on a decided edit changes nothing`() {
        val s = ReviewSession(listOf("1", "2")).step(listOf("1"), Decision.Accepted)
        assertSame(s, s.step(listOf("1"), Decision.Rejected))
    }
}
