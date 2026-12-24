package io.github.max1340.fb2repair.data

import androidx.compose.runtime.Immutable
import io.github.max1340.fb2repair.engine.Engine
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/** Предложение исправить данные книги. [changes] — только то, что поменяется. */
@Immutable
data class Fix(val id: String, val title: String, val changes: List<Change>, val origin: String) {
    enum class Field { Title, Author, Series }

    @Immutable
    data class Change(val field: Field, val old: String, val new: String)

    companion object {
        /** null — предлагать нечего. */
        fun from(o: JSONObject): Fix? {
            val next = o.optJSONObject("proposal") ?: return null
            fun series(from: JSONObject) = listOf(from.text("series"), from.text("series_no")).filter { it.isNotEmpty() }.joinToString(", ")
            val changes = listOf(
                Change(Field.Title, o.text("title"), next.text("title")),
                Change(Field.Author, o.text("author"), next.text("author")),
                Change(Field.Series, series(o), series(next)),
            ).filter { it.new.isNotEmpty() && it.new != it.old }
            return if (changes.isEmpty()) null else Fix(o.text("id"), o.text("title"), changes, o.text("origin"))
        }
    }
}

/** Проверка, которая идёт в фоне. */
@Immutable
data class Check(val running: Boolean = false, val done: Int = 0, val total: Int = 0) {
    val share get() = if (total == 0) 0f else done.toFloat() / total
}

@Immutable
data class Author(val name: String, val books: Int)

@Immutable
data class SameAuthor(val from: Author, val into: Author, val reason: String)

@Immutable
data class Authors(
    val all: List<Author> = emptyList(),
    val same: List<SameAuthor> = emptyList(),
    /** Уже объединённые: прежнее имя и нынешнее. */
    val merged: List<Pair<String, String>> = emptyList(),
    val ai: Check = Check(),
    val aiChecked: Boolean = false,
    val aiError: String = "",
) {
    companion object {
        fun from(o: JSONObject): Authors {
            val view = o.optJSONObject("authors") ?: JSONObject()
            val ai = o.optJSONObject("author_ai") ?: JSONObject()
            fun same(from: JSONObject, reason: String) = SameAuthor(
                Author(from.text("source"), from.optInt("source_count")), Author(from.text("into"), from.optInt("into_count")), reason,
            )
            val known = view.optJSONArray("suggestions").mapObjects { same(it, "") }
            // Причину модель пишет словами, у движка она служебная.
            val asked = ai.optJSONArray("suggestions").mapObjects { same(it, it.text("reason")) }
            return Authors(
                all = view.optJSONArray("authors").mapObjects { Author(it.text("name"), it.optInt("count")) },
                same = (known + asked).distinctBy { setOf(it.from.name, it.into.name) },
                merged = view.optJSONArray("merged").mapObjects { it.text("from") to it.text("to") },
                ai = Check(ai.optBoolean("running"), ai.optInt("done"), ai.optInt("total")),
                aiChecked = ai.optBoolean("checked"),
                aiError = ai.text("error"),
            )
        }
    }
}

/** Итог проверки файлов библиотеки. */
@Immutable
data class Files(
    val check: Check,
    val cancelled: Boolean,
    val error: String,
    val healthy: Int,
    val damaged: List<Damaged>,
    /** Замечания не о книгах: список книг, прерванные операции. */
    val notes: List<String>,
    /** Файлы, которые остались без книги. */
    val extras: List<String>,
    /** Сколько из [extras] — готовые книги. */
    val extraBooks: Int,
) {
    @Immutable
    data class Damaged(val id: String, val title: String, val problems: List<String>)

    companion object {
        /** Другие находки убирать опасно: их только показываем. */
        private val REMOVABLE = setOf("orphan_work", "orphan_session", "orphan_baseline", "orphan_library_file", "temp_leftover")

        fun from(o: JSONObject): Files {
            val extras = o.optJSONArray("extras").mapObjects { it }
            val (removable, rest) = extras.partition { it.text("code") in REMOVABLE }
            return Files(
                check = Check(o.optBoolean("running"), o.optInt("done"), o.optInt("total")),
                cancelled = o.optBoolean("cancelled"),
                error = o.text("error"),
                healthy = o.optJSONObject("summary")?.optInt("ok") ?: 0,
                damaged = o.optJSONArray("books").mapObjects { book ->
                    Damaged(book.text("id"), book.text("title"), book.optJSONArray("issues").mapObjects { it.text("message") }.distinct())
                }.filter { it.problems.isNotEmpty() },
                notes = (o.optJSONArray("index_issues").mapObjects { it } + rest + o.optJSONArray("intents").mapObjects { it })
                    .map { it.text("message") }.filter { it.isNotEmpty() }.distinct(),
                extras = removable.map { it.text("path") },
                extraBooks = removable.count { it.text("code") == "orphan_library_file" },
            )
        }
    }
}

@Immutable
data class OrderState(
    /** null — книги ещё не проверяли. */
    val books: Check? = null,
    val booksError: String = "",
    val fixes: List<Fix> = emptyList(),
    /** null — список авторов ещё не прочитан. */
    val authors: Authors? = null,
    /** null — файлы ещё не проверяли. */
    val files: Files? = null,
    /** Что-то записывается: повторное нажатие не нужно. */
    val busy: Boolean = false,
)

/** «Порядок в библиотеке»: данные книг, одинаковые авторы и целость файлов. */
class OrderModel(
    private val engine: Engine,
    private val scope: CoroutineScope,
    private val guarded: suspend (suspend () -> Unit) -> Unit,
    private val refresh: suspend () -> Unit,
    /** Показывает отказ движка; true — действие выполнено. */
    private val report: suspend (JSONObject) -> Boolean,
    private val done: OrderNotices,
) {
    val state = MutableStateFlow(OrderState())

    // -- данные книг --------------------------------------------------------------------

    fun checkBooks() {
        if (state.value.books?.running == true) return
        state.update { it.copy(books = Check(running = true), fixes = emptyList(), booksError = "") }
        run {
            var answer = engine.post("/api/library/metadata-scan/start")
            while (show(answer)) {
                delay(POLL_MS)
                answer = engine.post("/api/library/metadata-scan/status")
            }
        }
    }

    private fun show(scan: JSONObject): Boolean {
        val check = Check(scan.optBoolean("running"), scan.optInt("done"), scan.optInt("total"))
        val fixes = scan.optJSONArray("results").mapObjects { Fix.from(it) }.filterNotNull()
        state.update { it.copy(books = check, fixes = fixes, booksError = scan.text("error")) }
        return check.running
    }

    fun fix(ids: List<String>) = change {
        val result = engine.post("/api/library/metadata-fix/apply", JSONObject().put("ids", JSONArray(ids)))
        if (!report(result)) return@change
        val applied = result.optJSONArray("applied").mapObjects { it }
        val fixed = applied.filter { it.optBoolean("ok") }.map { it.text("id") }
        state.update { s -> s.copy(fixes = s.fixes.filterNot { it.id in fixed }) }
        val refusal = applied.firstOrNull { !it.optBoolean("ok") }
        if (refusal != null) report(refusal)
        else if (fixed.isNotEmpty()) done.fixed(fixed.size) { revert(fixed) }
    }

    private fun revert(ids: List<String>) = change {
        for (id in ids) if (!report(engine.post("/api/library/$id/metadata-fix/revert"))) break
    }

    fun keep(id: String) = change {
        if (report(engine.post("/api/library/$id/metadata-fix/dismiss"))) state.update { s -> s.copy(fixes = s.fixes.filterNot { it.id == id }) }
    }

    // -- авторы -------------------------------------------------------------------------

    fun openAuthors() = run { followAuthors(engine.post("/api/library/authors/overview")) }

    fun askAuthors() = run {
        val answer = engine.post("/api/library/authors/ai-check")
        if (report(answer)) followAuthors(answer)
    }

    private suspend fun followAuthors(first: JSONObject) {
        var answer = first
        while (show(Authors.from(answer))) {
            delay(POLL_MS)
            answer = engine.post("/api/library/authors/overview")
        }
    }

    private fun show(authors: Authors): Boolean {
        state.update { it.copy(authors = authors) }
        return authors.ai.running
    }

    fun merge(from: String, into: String) = change {
        val result = engine.post("/api/library/authors/merge", JSONObject().put("sources", JSONArray(listOf(from))).put("into", into))
        if (!report(result)) return@change
        show(Authors.from(result))
        done.merged(into) { unmerge(from) }
    }

    fun unmerge(name: String) = change {
        val result = engine.post("/api/library/authors/unmerge", JSONObject().put("name", name))
        if (report(result)) show(Authors.from(result))
    }

    fun different(pair: SameAuthor) = change {
        val result = engine.post("/api/library/authors/dismiss", JSONObject().put("a", pair.from.name).put("b", pair.into.name))
        if (report(result)) show(Authors.from(result))
    }

    // -- файлы --------------------------------------------------------------------------

    fun checkFiles() {
        if (state.value.files?.check?.running == true) return
        run { followFiles(engine.post("/api/library/integrity/start")) }
    }

    fun stopFiles() = run { engine.post("/api/library/integrity/cancel") }

    private suspend fun followFiles(first: JSONObject) {
        var files = Files.from(first)
        state.update { it.copy(files = files) }
        while (files.check.running) {
            delay(POLL_MS)
            files = Files.from(engine.get("/api/library/integrity/status"))
            state.update { it.copy(files = files) }
        }
    }

    fun removeExtras() = change {
        val paths = state.value.files?.extras.orEmpty()
        val size = paths.sumOf { File(it).length() }
        val result = engine.post("/api/library/integrity/cleanup", JSONObject().put("paths", JSONArray(paths)))
        if (!report(result)) return@change
        done.cleaned(size, result.optJSONArray("errors")?.length() ?: 0)
        followFiles(engine.post("/api/library/integrity/start"))
    }

    // -- общее --------------------------------------------------------------------------

    private fun run(block: suspend () -> Unit) {
        scope.launch { guarded(block) }
    }

    /** Меняет книги: полка перечитывается, второе такое же действие ждёт. */
    private fun change(block: suspend () -> Unit) {
        if (state.value.busy) return
        state.update { it.copy(busy = true) }
        scope.launch {
            guarded {
                block()
                refresh()
            }
            state.update { it.copy(busy = false) }
        }
    }

    private companion object {
        const val POLL_MS = 400L
    }
}

/** Сообщения об итоге: тексты и «Вернуть» живут там же, где остальные. */
interface OrderNotices {
    fun fixed(count: Int, undo: () -> Unit)
    fun merged(into: String, undo: () -> Unit)
    fun cleaned(bytes: Long, failed: Int)
}
