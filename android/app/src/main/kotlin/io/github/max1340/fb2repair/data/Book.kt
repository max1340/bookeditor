package io.github.max1340.fb2repair.data

import androidx.compose.runtime.Immutable
import org.json.JSONArray
import org.json.JSONObject

/** Книга на полке: запись библиотеки движка. */
@Immutable
data class Book(
    val id: String,
    val title: String,
    val author: String,
    val group: String,
    val cover: String,
    val format: String,
    val language: String,
    val status: String,
    val draft: Boolean,
    /** Правки изменились после обработки или последнего сохранения. */
    val unsaved: Boolean,
    val missing: Boolean,
    val edits: Int,
    val pending: Int,
    val sourcePath: String,
    val outputPath: String,
    val sourceKept: Boolean,
    val updatedAt: Long,
    /** Автор так, как он записан в файле: его правит пользователь. */
    val rawAuthor: String = author,
    val series: String = "",
    val seriesNo: String = "",
    /** Сколько потрачено на ИИ; null — ИИ книгу не трогал. */
    val cost: Double? = null,
    /** ИИ остановился на середине книги, и вычитку можно закончить с этого места. */
    val unfinished: Boolean = false,
    val addedAt: Long = 0,
) {
    /** Есть что записать в готовый файл. */
    val canSave: Boolean get() = (draft || unsaved) && status == "done"

    /** Форматы, в которых книгу можно отправить: свой и тот, в который умеет переводить движок. */
    val formats: List<String> get() = if (format in CONVERTIBLE) listOf(format) + (CONVERTIBLE - format) else listOf(format)

    companion object {
        /** Так движок называет автора, которого нет. Экран говорит об этом на своём языке. */
        private const val NO_AUTHOR = "Без автора"

        fun author(name: String) = if (name == NO_AUTHOR) "" else name

        fun from(o: JSONObject) = Book(
            id = o.text("id"),
            title = o.text("title"),
            author = author(o.text("author_display")),
            group = author(o.text("author_group").ifEmpty { o.text("author_display") }),
            cover = o.text("cover_url"),
            format = o.text("out_format").ifEmpty { o.text("ext") }.uppercase(),
            language = o.text("language"),
            status = o.text("status"),
            draft = o.optBoolean("is_draft"),
            unsaved = o.optBoolean("unsaved"),
            missing = o.optBoolean("missing_files"),
            edits = o.optInt("edits_total"),
            pending = o.optInt("pending_review_count"),
            sourcePath = o.text("source_path"),
            outputPath = if (o.optBoolean("output_exists")) o.text("output_path") else "",
            sourceKept = o.optBoolean("source_exists") || o.optBoolean("backup_exists"),
            updatedAt = o.optLong("updated_at"),
            // В файле бывает «Unknown Unknown»: править такое имя незачем, его пишут заново.
            rawAuthor = if (author(o.text("author_display")).isEmpty()) "" else o.text("author"),
            series = o.text("series"),
            seriesNo = o.text("series_no"),
            cost = o.number("ledger_cost_usd"),
            unfinished = o.text("status") == "done" && o.optBoolean("has_checkpoint"),
            addedAt = o.optLong("created_at"),
        )

        private val CONVERTIBLE = listOf("FB2", "EPUB")
    }
}

/** Книга в очереди обработки. */
@Immutable
data class QueueItem(
    val id: String,
    val path: String,
    val title: String,
    val author: String,
    val cover: String,
    val format: String,
    val status: String,
    val statusLabel: String,
    val percent: Int,
    val stage: String,
    val language: String = "",
    /** Язык, который выбрал пользователь; пусто — определяет движок. */
    val chosenLanguage: String = "",
) {
    companion object {
        fun from(o: JSONObject) = QueueItem(
            id = o.text("id"),
            path = o.text("path"),
            title = o.text("book_title").ifEmpty { o.text("name").substringBeforeLast('.') },
            author = Book.author(o.text("book_author_display")),
            cover = o.text("cover_url"),
            format = o.text("ext"),
            status = o.text("status"),
            statusLabel = o.text("status_label"),
            percent = o.optInt("item_pct"),
            stage = o.text("stage_detail"),
            language = o.text("language"),
            chosenLanguage = o.text("language_override"),
        )
    }
}

/** В отличие от optString не превращает JSON null в строку "null". */
fun JSONObject.text(key: String): String = if (isNull(key)) "" else optString(key).trim()

fun <T> JSONArray?.mapObjects(block: (JSONObject) -> T): List<T> =
    if (this == null) emptyList() else (0 until length()).mapNotNull { optJSONObject(it) }.map(block)
