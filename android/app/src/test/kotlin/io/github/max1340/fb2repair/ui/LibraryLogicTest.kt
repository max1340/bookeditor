package io.github.max1340.fb2repair.ui

import io.github.max1340.fb2repair.data.Book
import org.junit.Assert.assertEquals
import org.junit.Test

class LibraryLogicTest {

    private fun book(title: String, author: String, draft: Boolean = false) = Book(
        id = title, title = title, author = author, group = author, cover = "", format = "FB2", language = "ru",
        status = "done", draft = draft, unsaved = false, missing = false, edits = 0, pending = 0, sourcePath = "", outputPath = "",
        sourceKept = true, updatedAt = 0,
    )

    private val books = listOf(
        book("Степь", "Антон Чехов"),
        book("Белые ночи", "Фёдор Достоевский", draft = true),
        book("Каштанка", "Антон Чехов"),
    )

    private fun titles(shelf: Shelf, query: String = "") = shelve(books, shelf, query).map { (a, b) -> a to b.map { it.title } }

    @Test
    fun groupsByAuthorAndSortsTitles() = assertEquals(
        listOf("Антон Чехов" to listOf("Каштанка", "Степь"), "Фёдор Достоевский" to listOf("Белые ночи")),
        titles(Shelf.All),
    )

    @Test
    fun tabsSplitDraftsAndReady() {
        assertEquals(listOf("Фёдор Достоевский" to listOf("Белые ночи")), titles(Shelf.Drafts))
        assertEquals(listOf("Антон Чехов" to listOf("Каштанка", "Степь")), titles(Shelf.Ready))
    }

    @Test
    fun searchIgnoresCaseYoAndWordOrder() {
        assertEquals(listOf("Фёдор Достоевский" to listOf("Белые ночи")), titles(Shelf.All, "НОЧИ федор "))
        assertEquals(emptyList<Any>(), titles(Shelf.All, "чехов ночи"))
    }

    /** Эталон посчитан функциями coverTone и computeBookInitials из frontend/js/utils.js. */
    @Test
    fun coversMatchDesktop() {
        assertEquals(EXPECTED, listOf("Каштанка", "Белые ночи", "Alice’s Adventures in Wonderland", "«Нос»")
            .map { "${coverTone(it, "")} ${initials(it, "")}" })
    }

    private companion object {
        val EXPECTED = listOf("3 КА", "1 БН", "2 AA", "6 НО")
    }
}
