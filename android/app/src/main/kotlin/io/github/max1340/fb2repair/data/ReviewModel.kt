package io.github.max1340.fb2repair.data

import android.util.Log
import androidx.compose.runtime.Immutable
import io.github.max1340.fb2repair.engine.Engine
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONObject

@Immutable
data class ReviewState(
    val book: String = "",
    val loading: Boolean = false,
    /** null — ошибки нет; пустая строка — причина неизвестна. */
    val error: String? = null,
    val edits: List<Edit> = emptyList(),
    val session: ReviewSession? = null,
)

/**
 * Правки открытой книги. Решение сразу видно на экране, а в движок уходит следом и строго по очереди:
 * быстрые нажатия не теряются и не обгоняют друг друга.
 */
class ReviewModel(
    private val engine: Engine,
    private val scope: CoroutineScope,
    private val onChanged: suspend () -> Unit,
    private val onError: suspend (String) -> Unit,
) {
    val state = MutableStateFlow(ReviewState())
    private val order = Mutex()
    private var changed: Job? = null

    fun open(book: String) {
        val now = state.value
        if (now.book == book && now.error == null) return
        state.value = ReviewState(book, loading = true)
        scope.launch { order.withLock { load(book) } }
    }

    /** Начинает проверку спорных правок заново; прерванная продолжается с того же места. */
    fun begin(ids: List<String>? = null) = state.update { s ->
        if (ids == null && s.session?.current != null) s
        else s.copy(session = ReviewSession(ids ?: s.edits.filter { it.disputed }.map { it.id }))
    }

    /** Решение в проверке по одной; null — пропустить. */
    fun step(ids: List<String>, decision: Decision?) {
        val session = state.value.session ?: return
        val next = session.step(ids, decision)
        if (next === session) return
        state.update { it.copy(session = next) }
        if (decision != null) decide(next.log.last().ids, decision)
    }

    fun undoStep() {
        val last = state.value.session?.log?.lastOrNull() ?: return
        state.update { it.copy(session = it.session?.undone()) }
        // В проверку попадают только спорные правки, поэтому прежнее решение всегда одно.
        if (last.decision != null) decide(last.ids, Decision.Pending)
    }

    fun decide(ids: List<String>, decision: Decision) = decide(ids.associateWith { decision })

    fun decide(decisions: Map<String, Decision>) {
        val book = state.value.book
        if (book.isEmpty() || decisions.isEmpty()) return
        state.update { s ->
            s.copy(edits = s.edits.map { e -> decisions[e.id]?.let { e.copy(decision = it) } ?: e })
        }
        scope.launch {
            order.withLock {
                val body = JSONObject().put("decisions", JSONObject(decisions.mapValues { it.value.wire }))
                val error = send { engine.post(path(book, "decide"), body) }
                if (error != null) {
                    // На экране должно быть то, что записано на самом деле.
                    if (state.value.book == book) load(book)
                    onError(error)
                }
            }
            changed?.cancel()
            changed = scope.launch {
                delay(400)
                onChanged()
            }
        }
    }

    /** Дожидается записи всех решений, выполняет [block] и закрывает правки: после него они устарели. */
    suspend fun <T> settled(book: String, block: suspend () -> T): T = order.withLock {
        try {
            block()
        } finally {
            // Загрузка, которая ждёт своей очереди, прочитает уже новое состояние книги.
            state.update { if (it.book == book && !it.loading) ReviewState() else it }
        }
    }

    /** Пользователь ушёл от книги: движок может освободить память. */
    fun close() {
        val book = state.value.book
        if (book.isEmpty()) return
        state.value = ReviewState()
        scope.launch {
            order.withLock { if (state.value.book != book) send { engine.post(path(book, "close")) } }
        }
    }

    private suspend fun load(book: String) {
        var edits = emptyList<Edit>()
        val error = send {
            engine.get(path(book, "edits")).also { edits = it.optJSONArray("edits").mapObjects(Edit::from) }
        }
        state.update { s ->
            if (s.book != book) s
            else {
                val known = edits.filter { it.disputed }.mapTo(HashSet()) { it.id }
                // После сбоя записи проверка продолжается с тем, что осталось спорным.
                val session = s.session?.let { ReviewSession(it.ids.filter { id -> id in known }) }
                ReviewState(book, error = error, edits = edits, session = session)
            }
        }
    }

    /** null — выполнено, иначе текст ошибки (пустой, если движок его не дал). */
    private suspend fun send(call: suspend () -> JSONObject): String? = try {
        val result = call()
        if (result.optBoolean("ok", true)) null else result.text("message")
    } catch (e: CancellationException) {
        throw e
    } catch (e: Exception) {
        Log.e("Review", "edits", e)
        ""
    }

    companion object {
        fun path(book: String, action: String) = "/api/mobile/books/$book/$action"
    }
}
