package io.github.max1340.fb2repair.data

import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.roundToInt

/** Место в книге: блок и символ в нём. От размера шрифта и экрана не зависит. */
data class Place(val block: Int, val offset: Int = 0) : Comparable<Place> {
    override fun compareTo(other: Place) = compareValuesBy(this, other, { it.block }, { it.offset })
}

class Picture(val file: String, val width: Int, val height: Int)

/** Отметка в тексте блока: начертание, ссылка, сноска или картинка в строке. Виды описаны в reader.py. */
class Mark(val start: Int, val end: Int, val kind: String, val value: String = "", val picture: Picture? = null)

class Block(
    val kind: String,
    val text: String = "",
    val level: Int = 0,
    val align: String = "",
    val marks: List<Mark> = emptyList(),
    val picture: Picture? = null,
    /** Абзацы движка, из которых набран блок. */
    val lines: List<Line> = emptyList(),
)

/** Абзац внутри блока: [number] — его номер у движка (−1 — править нельзя), [start] — где начинается. */
class Line(val number: Int, val start: Int)

/** Место правки в тексте. [ranges] — спорные слова; у решённой правки известен только абзац. */
class Spot(val edit: String, val block: Int, val paragraph: Int, val ranges: List<IntRange> = emptyList()) {
    val place get() = Place(block, ranges.firstOrNull()?.first ?: 0)
}

class Heading(val title: String, val level: Int, val block: Int)

/** Найденное в книге: [before] и [after] — соседний текст для списка. */
class Found(val place: Place, val length: Int, val before: String = "", val match: String = "", val after: String = "")

/** Книга, разобранная для чтения. */
class BookText(
    val title: String,
    val language: String,
    val blocks: List<Block>,
    /** Блоки, с которых начинается новая страница. */
    val starts: List<Int>,
    val contents: List<Heading>,
    val targets: Map<String, Int> = emptyMap(),
    val notes: Map<String, IntRange> = emptyMap(),
    /** Где кончается сам текст: дальше идут примечания, на долю прочитанного они не влияют. */
    val main: Int = blocks.size,
    /** Места правок по порядку в книге. */
    val spots: List<Spot> = emptyList(),
) {
    /** false — рабочей копии книги нет, открыт готовый файл. */
    val editable = blocks.any { it.lines.isNotEmpty() }

    /** Сколько символов стоит перед каждым блоком. Единица на блок различает и картинки без текста. */
    private val before = IntArray(blocks.size + 1).also { sum ->
        blocks.forEachIndexed { i, b -> sum[i + 1] = sum[i] + b.text.length + 1 }
    }
    private val total = before[main].coerceAtLeast(1)

    /** Какая часть книги прочитана, если дочитано до [place]. */
    fun share(place: Place): Float =
        ((before[place.block.coerceIn(0, blocks.size)] + place.offset) / total.toFloat()).coerceIn(0f, 1f)

    fun placeAt(share: Float): Place {
        val at = (share.coerceIn(0f, 1f) * total).roundToInt().coerceAtMost(total - 1)
        val block = before.binarySearch(at).let { if (it >= 0) it else -it - 2 }.coerceIn(0, (blocks.size - 1).coerceAtLeast(0))
        return Place(block, at - before[block])
    }

    /** Номер части книги, которая раскладывается по страницам отдельно. */
    fun partOf(block: Int): Int = starts.binarySearch(block).let { if (it >= 0) it else -it - 2 }.coerceAtLeast(0)

    fun part(index: Int): IntRange = starts[index] until (starts.getOrNull(index + 1) ?: blocks.size)

    /** Глава, к которой относится [block]. */
    fun headingAt(block: Int): Heading? = contents.filter { it.block <= block }.maxByOrNull { it.block }

    /** Сохранённое место могло остаться от прежней версии книги. */
    fun fit(place: Place): Place = when {
        blocks.isEmpty() || place.block < 0 -> Place(0)
        place.block >= blocks.size -> Place(blocks.size - 1)
        else -> Place(place.block, place.offset.coerceIn(0, blocks[place.block].text.length))
    }

    /** Номер абзаца, который стоит в [place]; −1 — исправить его вручную нельзя. */
    fun paragraphAt(place: Place): Int = blocks[place.block].lines.lastOrNull { it.start <= place.offset }?.number ?: -1

    /** Абзац целиком: так его видно на странице, пока он выбран. */
    fun whole(place: Place): Found {
        val lines = blocks[place.block].lines
        val start = lines.lastOrNull { it.start <= place.offset }?.start ?: 0
        val end = lines.firstOrNull { it.start > place.offset }?.let { it.start - 1 } ?: blocks[place.block].text.length
        return Found(Place(place.block, start), end - start)
    }

    /** Первая из [spots] после [place]; за концом книги поиск продолжается с начала. */
    fun next(spots: List<Spot>, place: Place): Spot? = spots.firstOrNull { it.place >= place } ?: spots.firstOrNull()

    private val folded by lazy { blocks.map { fold(it.text) } }

    fun search(query: String, limit: Int = 300): List<Found> {
        val wanted = fold(query.trim())
        if (wanted.length < 2) return emptyList()
        val out = mutableListOf<Found>()
        folded.forEachIndexed { i, text ->
            var at = text.indexOf(wanted)
            while (at >= 0) {
                val end = at + wanted.length
                val source = blocks[i].text
                val from = (at - AROUND).coerceAtLeast(0).let { if (it == 0) 0 else source.indexOf(' ', it).let { s -> if (s in 0 until at) s + 1 else at } }
                val to = (end + AROUND * 2).coerceAtMost(source.length)
                    .let { if (it == source.length) it else source.lastIndexOf(' ', it).let { s -> if (s > end) s else end } }
                out += Found(
                    Place(i, at), wanted.length,
                    (if (from > 0) "…" else "") + source.substring(from, at).oneLine(), source.substring(at, end).oneLine(),
                    source.substring(end, to).oneLine() + if (to < source.length) "…" else "",
                )
                if (out.size >= limit) return out
                at = text.indexOf(wanted, end)
            }
        }
        return out
    }

    companion object {
        private const val AROUND = 36

        /** Длина не меняется, поэтому найденное место совпадает с местом в тексте. */
        private fun fold(text: String) = String(CharArray(text.length) { i ->
            when (val ch = text[i].lowercaseChar()) {
                'ё' -> 'е'
                '\u00a0', '\n' -> ' '
                else -> ch
            }
        })

        private fun String.oneLine() = replace('\n', ' ')

        fun from(o: JSONObject): BookText {
            val rows = o.getJSONArray("blocks")
            val blocks = List(rows.length()) { block(rows.getJSONObject(it)) }
            return BookText(
                title = o.text("title"),
                language = o.text("lang"),
                blocks = blocks,
                starts = o.getJSONArray("starts").let { a -> List(a.length()) { a.getInt(it) } },
                contents = o.getJSONArray("toc").let { a ->
                    List(a.length()) { i -> a.getJSONArray(i).let { Heading(it.getString(0), it.getInt(1), it.getInt(2)) } }
                },
                targets = o.getJSONObject("targets").let { t -> t.keys().asSequence().associateWith { t.getInt(it) } },
                notes = o.getJSONObject("notes").let { n ->
                    n.keys().asSequence().associateWith { n.getJSONArray(it).let { r -> r.getInt(0) until r.getInt(1) } }
                },
                main = o.getInt("main"),
                spots = o.optJSONArray("spots")?.let(::spots).orEmpty(),
            )
        }

        private fun block(o: JSONObject) = Block(
            kind = o.getString("k"),
            text = o.optString("t"),
            level = o.optInt("l"),
            align = o.optString("a"),
            marks = o.optJSONArray("s")?.let { marks(it) }.orEmpty(),
            picture = if (o.has("f")) picture(o) else null,
            lines = o.optJSONArray("p")?.let { a -> List(a.length()) { i -> a.getJSONArray(i).let { Line(it.getInt(0), it.getInt(1)) } } }.orEmpty(),
        )

        private fun spots(a: JSONArray) = List(a.length()) { i ->
            val s = a.getJSONArray(i)
            val ranges = s.getJSONArray(3)
            Spot(s.getString(0), s.getInt(1), s.getInt(2), List(ranges.length()) { n -> ranges.getJSONArray(n).let { it.getInt(0) until it.getInt(1) } })
        }.sortedBy { it.place }

        private fun marks(a: JSONArray) = List(a.length()) { i ->
            val s = a.getJSONArray(i)
            val picture = s.optJSONObject(3)?.let(::picture)
            Mark(s.getInt(0), s.getInt(1), s.getString(2), if (picture == null) s.optString(3) else "", picture)
        }

        private fun picture(o: JSONObject) = Picture(o.getString("f"), o.getInt("w"), o.getInt("h"))
    }
}
