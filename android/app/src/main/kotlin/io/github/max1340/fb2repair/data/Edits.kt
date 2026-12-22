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
    /** Этот абзац потом исправили вручную: сначала отменяется ручная правка. */
    val covered: Boolean = false,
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
                covered = o.optBoolean("covered"),
            )
        }
    }
}

/** Какой абзац исправляют: тот, где стоит правка [edit], или абзац книги под номером [number]. */
class Target(private val edit: String, private val number: Int = -1) {
    fun json(): JSONObject = if (number >= 0) JSONObject().put("p", number) else JSONObject().put("id", edit)
}

/** Абзац для ручной правки; [error] == null — текст прочитан. [pending] — в нём есть другие спорные правки. */
class Paragraph(val text: String = "", val error: String? = null, val pending: Boolean = false)

/** Проверка по одной правке: очередь и журнал решений, из которого работает отмена. */
@Immutable
data class ReviewSession(val ids: List<String>, val log: List<Step> = emptyList()) {

    /** [decision] == null — правку пропустили. [manual] — ручная правка, которой заменили предложенную. */
    @Immutable
    data class Step(val ids: List<String>, val decision: Decision?, val manual: String = "")

    private val handled = log.flatMapTo(HashSet()) { it.ids }

    val current: String? = ids.firstOrNull { it !in handled }
    val done get() = handled.size
    val skipped: List<String> get() = log.filter { it.decision == null }.flatMap { it.ids }

    fun count(decision: Decision) = log.filter { it.decision == decision && it.manual.isEmpty() }.sumOf { it.ids.size }

    val rewritten get() = log.count { it.manual.isNotEmpty() }

    fun left() = ids.filter { it !in handled }

    fun step(ids: List<String>, decision: Decision?, manual: String = ""): ReviewSession {
        val fresh = ids.filter { it !in handled }
        return if (fresh.isEmpty()) this else copy(log = log + Step(fresh, decision, manual))
    }

    /** Абзац исправили вручную: вместе с ним решены все его спорные правки ([decisions]). */
    fun rewrite(decisions: Map<String, Decision>, manual: String): ReviewSession {
        val own = decisions.filterKeys { it in ids }
        return if (own.isEmpty()) this else step(own.keys.toList(), own.values.first(), manual)
    }

    fun undone() = copy(log = log.dropLast(1))
}
