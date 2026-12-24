package io.github.max1340.fb2repair.ui

import io.github.max1340.fb2repair.data.Authors
import io.github.max1340.fb2repair.data.Book
import io.github.max1340.fb2repair.data.Files
import io.github.max1340.fb2repair.data.Fix
import io.github.max1340.fb2repair.data.Host
import io.github.max1340.fb2repair.data.Report
import io.github.max1340.fb2repair.data.Tuning
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import java.io.File

class OrderLogicTest {

    @Test
    fun `fix shows only what will change`() {
        val fix = Fix.from(
            JSONObject(
                """{"id":"a","title":"01. Муму","author":"","series":"Повести","series_no":2,"origin":"ai",
                "proposal":{"title":"Муму","author":"Иван Тургенев","series":"Повести","series_no":2}}"""
            )
        )!!
        assertEquals(
            listOf(Fix.Change(Fix.Field.Title, "01. Муму", "Муму"), Fix.Change(Fix.Field.Author, "", "Иван Тургенев")), fix.changes,
        )
        assertEquals("ai", fix.origin)
    }

    @Test
    fun `empty proposal is not a fix`() {
        // Пустое поле в предложении значит «не знаю», а не «стереть».
        assertNull(Fix.from(JSONObject("""{"id":"a","title":"Муму","author":"Иван Тургенев","proposal":{"title":"Муму","author":""}}""")))
        assertNull(Fix.from(JSONObject("""{"id":"a","title":"Муму"}""")))
    }

    @Test
    fun `the same pair from the engine and from ai is shown once`() {
        val authors = Authors.from(
            JSONObject(
                """{"authors":{"authors":[{"name":"А. Чехов","count":1},{"name":"Антон Чехов","count":2}],
                "suggestions":[{"source":"А. Чехов","into":"Антон Чехов","source_count":1,"into_count":2,"reason":"initials"}],
                "merged":[{"from":"Чехов","to":"Антон Чехов"}]},
                "author_ai":{"checked":true,"suggestions":[{"source":"Антон Чехов","into":"А. Чехов","reason":"один человек"},
                {"source":"Boz","into":"Чарльз Диккенс","reason":"псевдоним"}]}}"""
            )
        )
        assertEquals(listOf("А. Чехов" to "", "Boz" to "псевдоним"), authors.same.map { it.from.name to it.reason })
        assertEquals(listOf("Чехов" to "Антон Чехов"), authors.merged)
    }

    @Test
    fun `only known leftovers can be removed`() {
        val files = Files.from(
            JSONObject(
                """{"summary":{"ok":1},"books":[{"id":"a","title":"Муму","issues":[]},
                {"id":"b","title":"Степь","issues":[{"message":"Нет файла"},{"message":"Нет файла"}]}],
                "extras":[{"code":"orphan_work","path":"/w","message":"w"},{"code":"orphan_library_file","path":"/b","message":"b"},
                {"code":"corrupt_index_backup","path":"/c","message":"копия списка"}]}"""
            )
        )
        assertEquals(listOf("/w", "/b"), files.extras)
        assertEquals(1, files.extraBooks)
        assertEquals(listOf("копия списка"), files.notes)
        assertEquals(listOf(Files.Damaged("b", "Степь", listOf("Нет файла"))), files.damaged)
    }

    @Test
    fun `tuning survives the trip to the engine and back`() {
        val tuning = Tuning(false, false, 4, 1, 40, 3000, 300, "deepinfra/fp8", "DeepInfra", true)
        assertEquals(tuning, Tuning.from(tuning.json()))
        assertEquals(Tuning(), Tuning.from(JSONObject()))
    }

    @Test
    fun `host is told apart by precision`() {
        val host = Host.from(
            JSONObject("""{"tag":"deepinfra/fp8","provider_name":"DeepInfra","quantization":"fp8","pricing":{"prompt_per_1m":0.1,"completion_per_1m":null}}""")
        )
        assertEquals("DeepInfra, fp8", host.label)
        assertEquals(0.1, host.input!!, 0.0)
        assertNull(host.output)
        assertEquals("Ionstream", Host.from(JSONObject("""{"tag":"ionstream","provider_name":"Ionstream","quantization":"unknown"}""")).label)
    }

    @Test
    fun `missing author has no name`() {
        val book = Book.from(JSONObject("""{"author":"Unknown Unknown","author_display":"Без автора","author_group":"Без автора"}"""))
        assertEquals(listOf("", "", ""), listOf(book.author, book.group, book.rawAuthor))
    }

    @Test
    fun `report has no keys`() {
        val text = "401 for my-own-server-key, Bearer abc.def-123, ?key=AIzaSyA1234567890&x=1, sk-or-v1-0123456789, \"api_key\": \"old-secret\", книга «Ключ»"
        assertEquals(
            "401 for ***, Bearer ***, ?key=***&x=1, sk-***, \"api_key\": \"***\", книга «Ключ»",
            Report.mask(text, listOf("my-own-server-key", "")),
        )
    }

    @Test
    fun `log tail starts with a whole line`() {
        val file = File.createTempFile("log", "")
        try {
            file.writeText("первая строка\nвторая\nтретья\n")
            assertEquals("третья\n", Report.tail(file, 20))
            assertEquals(file.readText(), Report.tail(file, 1000))
            assertEquals("", Report.tail(File(file.path + ".none"), 10))
        } finally {
            file.delete()
        }
    }
}
