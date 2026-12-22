package io.github.max1340.fb2repair.data

import androidx.compose.runtime.Immutable
import org.json.JSONObject

/** Книга в корзине. [damaged] — запись повреждена, вернуть её нельзя. */
@Immutable
data class TrashItem(val token: String, val title: String, val author: String, val removedAt: Long, val damaged: Boolean) {
    companion object {
        fun from(o: JSONObject) =
            TrashItem(o.text("token"), o.text("title"), o.text("author"), o.optLong("removed_ms"), o.optBoolean("damaged"))
    }
}

/** Название, автор и серия, которые правит пользователь. */
data class BookData(val title: String, val author: String, val series: String, val number: String) {
    fun json(): JSONObject =
        JSONObject().put("title", title).put("author", author).put("series", series).put("series_no", number)
}

enum class Period(val id: String) { Week("7d"), Month("30d"), All("all") }

/** Расходы на ИИ за период. */
@Immutable
data class Usage(
    val cost: Double,
    val requests: Int,
    val tokens: Long,
    /** Запросы, для которых тариф модели неизвестен: в сумму они не вошли. */
    val unknown: Int,
    /** Шаг графика: day, week или month. */
    val step: String,
    val series: List<Bar>,
    val books: List<Line>,
    val models: List<Line>,
) {
    @Immutable
    data class Bar(val start: Long, val cost: Double)

    @Immutable
    data class Line(val id: String, val title: String, val cost: Double, val tokens: Long, val requests: Int, val unknown: Int)

    val empty get() = requests == 0 && tokens == 0L

    companion object {
        fun from(o: JSONObject): Usage {
            val total = o.optJSONObject("total") ?: JSONObject()
            return Usage(
                cost = total.optDouble("cost_usd", 0.0),
                requests = total.optInt("requests"),
                tokens = tokens(total),
                unknown = total.optInt("unknown_cost_events"),
                step = o.text("bucket"),
                series = o.optJSONArray("series").mapObjects { Bar(it.optLong("start_ms"), it.optDouble("cost_usd", 0.0)) },
                books = o.optJSONArray("books").mapObjects { line(it, it.text("book_id"), it.text("title")) },
                models = o.optJSONArray("models").mapObjects { line(it, it.text("provider") + "/" + it.text("model"), it.text("model")) },
            )
        }

        private fun line(o: JSONObject, id: String, title: String) = Line(
            id, title, o.optDouble("cost_usd", 0.0), tokens(o), o.optInt("requests"), o.optInt("unknown_cost_events"),
        )

        private fun tokens(o: JSONObject) = o.optLong("tokens_in") + o.optLong("tokens_out")
    }
}

/** Слова из строки «Велес, Седой Клык»; уже добавленные и повторы пропускаются. */
internal fun newTerms(text: String, known: List<String>): List<String> {
    val seen = known.mapTo(HashSet()) { it.lowercase() }
    return text.split(',', ';', '\n').map { it.trim().replace(Regex("\\s+"), " ") }
        .filter { it.isNotEmpty() && seen.add(it.lowercase()) }
}
