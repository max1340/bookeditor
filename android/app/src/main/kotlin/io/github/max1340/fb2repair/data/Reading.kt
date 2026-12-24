package io.github.max1340.fb2repair.data

import android.util.AtomicFile
import android.util.Log
import androidx.compose.runtime.Immutable
import io.github.max1340.fb2repair.engine.Engine
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/** Закладка. [text] — начало страницы, [chapter] — глава. */
@Immutable
data class Bookmark(val place: Place, val share: Float, val chapter: String, val text: String)

/** Что известно о чтении одной книги. [time] — когда её читали, ноль — не открывали. */
@Immutable
data class Reading(
    val place: Place = Place(0),
    val share: Float = 0f,
    val time: Long = 0,
    val bookmarks: List<Bookmark> = emptyList(),
) {
    val percent: Int get() = (share * 100).toInt()

    fun json(): JSONObject = put(JSONObject(), place, share).put("time", time)
        .put("marks", JSONArray(bookmarks.map { put(JSONObject(), it.place, it.share).put("chapter", it.chapter).put("text", it.text) }))

    companion object {
        fun from(o: JSONObject) = Reading(
            place(o), o.optDouble("share", 0.0).toFloat(), o.optLong("time"),
            o.optJSONArray("marks").mapObjects { Bookmark(place(it), it.optDouble("share", 0.0).toFloat(), it.text("chapter"), it.text("text")) },
        )

        private fun place(o: JSONObject) = Place(o.optInt("block"), o.optInt("offset"))

        private fun put(o: JSONObject, place: Place, share: Float) =
            o.put("block", place.block).put("offset", place.offset).put("share", share.toDouble())
    }
}

/** Место в каждой книге и закладки. Хранятся рядом с движком, но не в нём: на текст книги они не влияют. */
class ReadingStore(file: File, private val scope: CoroutineScope) {

    private val file = AtomicFile(file)
    private val books = MutableStateFlow(load())
    val state: StateFlow<Map<String, Reading>> = books
    private var writing: Job? = null

    fun update(book: String, change: (Reading) -> Reading) = change { it + (book to change(it[book] ?: Reading())) }

    /** Книги больше нет: место в ней хранить незачем. */
    fun forget(book: String) {
        if (book in books.value) change { it - book }
    }

    private fun change(next: (Map<String, Reading>) -> Map<String, Reading>) {
        books.update(next)
        // Быстро листая, пишем один раз; отложенная запись всегда берёт последнее состояние.
        if (writing?.isActive != true) writing = scope.launch {
            delay(400)
            write()
        }
    }

    /** Приложение уходит в фон, и ждать отложенной записи нельзя. */
    fun flush() {
        if (writing?.isActive != true) return
        writing?.cancel()
        scope.launch { write() }
    }

    private suspend fun write() {
        val json = JSONObject()
        books.value.forEach { (id, reading) -> json.put(id, reading.json()) }
        withContext(order) {
            try {
                val out = file.startWrite()
                try {
                    out.write(json.toString().toByteArray())
                    file.finishWrite(out)
                } catch (e: Exception) {
                    file.failWrite(out)
                    throw e
                }
            } catch (e: Exception) {
                Log.e("Reading", "save", e)
            }
        }
    }

    private fun load(): Map<String, Reading> = try {
        val json = JSONObject(String(file.readFully()))
        json.keys().asSequence().associateWith { Reading.from(json.getJSONObject(it)) }
    } catch (_: Exception) {  // файла ещё нет или он повреждён: читаем с начала
        emptyMap()
    }

    private companion object {
        val order = Dispatchers.IO.limitedParallelism(1)
    }
}

@Immutable
data class ReaderState(
    val book: String = "",
    /** null — ошибки нет; пустая строка — причина неизвестна. */
    val error: String? = null,
    val text: BookText? = null,
)

/** Книга, открытая для чтения. */
class ReaderModel(
    private val engine: Engine,
    private val scope: CoroutineScope,
    private val folder: File,
    /** Дожидается решений, которые ещё не дошли до движка. */
    private val afterDecisions: suspend (read: suspend () -> JSONObject) -> JSONObject,
) {
    val state = MutableStateFlow(ReaderState())

    /** Листает кнопками громкости; null — кнопки меняют громкость. */
    var onVolumeKey: ((forward: Boolean) -> Unit)? = null

    private var job: Job? = null

    fun open(book: String) {
        val now = state.value
        if (now.book == book && now.error == null) return
        state.value = ReaderState(book)
        job?.cancel()
        job = scope.launch { state.value = read(book) }
    }

    /** Правку приняли или абзац исправили: на экране остаётся прежний текст, пока читается новый. */
    fun refresh() {
        val book = state.value.takeIf { it.text != null }?.book ?: return
        job?.cancel()
        job = scope.launch { read(book).let { if (it.text != null) state.value = it } }
    }

    private suspend fun read(book: String): ReaderState {
        val next = try {
            val json = afterDecisions { engine.post(ReviewModel.path(book, "read"), JSONObject().put("dir", folder.path)) }
            if (json.optBoolean("ok")) withContext(Dispatchers.Default) { ReaderState(book, text = BookText.from(json)) }
            else ReaderState(book, error = json.text("message"))
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Log.e("Reader", "open", e)
            ReaderState(book, error = "")
        }
        // Книга без единого абзаца — та же ошибка: показывать нечего.
        return if (next.text?.blocks?.isEmpty() == true) ReaderState(book, error = "") else next
    }

    /** Освобождает текст: после правок книга откроется уже исправленной. */
    fun close() {
        job?.cancel()
        state.value = ReaderState()
    }
}
