package io.github.max1340.fb2repair.data

import androidx.compose.runtime.Immutable
import org.json.JSONObject

enum class Decision(val wire: String) {
    Pending("pending"), Accepted("accepted"), Rejected("rejected");

    companion object {
        fun from(value: String) = entries.firstOrNull { it.wire == value } ?: Accepted
    }
}

enum class Change { Same, Removed, Added }

@Immutable
data class Part(val change: Change, val text: String)

/** Правка в книге. [parts] — общая строка: что осталось, что убрано и что добавлено. */
@Immutable
data class Edit(
    val id: String,
    val kind: String,
    val group: String,
    val reason: String,
    val chapter: String,
    val decision: Decision,
    /** Правка структуры книги: принять или отклонить её отдельно нельзя. */
    val locked: Boolean,
    val parts: List<Part>,
    val lead: String = "",
    val next: String = "",
) {
    val disputed get() = decision == Decision.Pending && !locked

    companion object {
        fun from(o: JSONObject): Edit {
            val raw = o.optJSONArray("parts")
            return Edit(
                id = o.text("id"),
                kind = o.text("kind"),
                group = o.text("group"),
                reason = o.text("reason"),
                chapter = o.text("chapter"),
                decision = Decision.from(o.text("decision")),
                locked = o.optBoolean("locked"),
                parts = (0 until (raw?.length() ?: 0)).map { i ->
                    val part = raw!!.getJSONArray(i)
                    val change = when (part.getInt(0)) { -1 -> Change.Removed; 1 -> Change.Added; else -> Change.Same }
                    Part(change, part.getString(1))
                },
                lead = o.text("lead"),
                next = o.text("next"),
            )
        }
    }
}

/** Проверка по одной правке: очередь и журнал решений, из которого работает отмена. */
@Immutable
data class ReviewSession(val ids: List<String>, val log: List<Step> = emptyList()) {

    /** [decision] == null — правку пропустили. */
    @Immutable
    data class Step(val ids: List<String>, val decision: Decision?)

    private val handled = log.flatMapTo(HashSet()) { it.ids }

    val current: String? = ids.firstOrNull { it !in handled }
    val done get() = handled.size
    val skipped: List<String> get() = log.filter { it.decision == null }.flatMap { it.ids }

    fun count(decision: Decision) = log.filter { it.decision == decision }.sumOf { it.ids.size }

    fun left() = ids.filter { it !in handled }

    fun step(ids: List<String>, decision: Decision?): ReviewSession {
        val fresh = ids.filter { it !in handled }
        return if (fresh.isEmpty()) this else copy(log = log + Step(fresh, decision))
    }

    fun undone() = copy(log = log.dropLast(1))
}
