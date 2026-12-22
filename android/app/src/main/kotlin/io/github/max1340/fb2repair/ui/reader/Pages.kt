package io.github.max1340.fb2repair.ui.reader

import io.github.max1340.fb2repair.data.Place

/** Разложенный на строки блок книги. Картинка — одна строка. */
interface Piece {
    val block: Int
    val lines: Int

    /** Отступы сверху и снизу. Соседние не складываются: берётся больший. */
    val before: Int
    val after: Int

    /** Заголовок не остаётся внизу страницы без текста. */
    val heading: Boolean

    /** Пустая строка: на границе страниц она не нужна. */
    val blank: Boolean

    /** Верх строки; для [lines] — высота всего блока. */
    fun top(line: Int): Int

    /** Первый символ строки; для [lines] — длина текста. */
    fun start(line: Int): Int
}

/** Строки [from] until [to] блока, которые стоят на странице на высоте [y]. */
class Slice(val piece: Piece, val from: Int, val to: Int, val y: Int) {
    val height: Int get() = piece.top(to) - piece.top(from)
}

class Page(val slices: List<Slice>, val start: Place, val end: Place) {
    operator fun contains(place: Place) = place >= start && place < end
}

/** Раскладывает [pieces] по страницам высотой [height]. */
fun paginate(pieces: List<Piece>, height: Int): List<Page> {
    val pages = mutableListOf<Page>()
    var slices = mutableListOf<Slice>()
    var y = 0
    var gap = 0

    fun space(piece: Piece, line: Int) = if (slices.isEmpty() || line > 0) 0 else maxOf(gap, piece.before)

    fun put(piece: Piece, from: Int, to: Int) {
        val top = y + space(piece, from)
        val slice = Slice(piece, from, to, top)
        slices += slice
        y = top + slice.height
        gap = piece.after
    }

    fun close() {
        if (slices.isNotEmpty()) pages += page(slices)
        slices = mutableListOf()
        y = 0
        gap = 0
    }

    for (piece in pieces) {
        if (piece.blank) {
            gap = maxOf(gap, piece.before)
            continue
        }
        var line = 0
        while (line < piece.lines) {
            val room = height - y - space(piece, line)
            var fits = 0
            while (line + fits < piece.lines && piece.top(line + fits + 1) - piece.top(line) <= room) fits++
            val rest = piece.lines - line
            val take = when {
                fits >= rest -> rest
                slices.isNotEmpty() && (piece.heading || line == 0 && fits == 1) -> 0  // первая строка не остаётся внизу одна
                rest - fits == 1 && fits > 2 -> fits - 1  // и последняя не уходит одна наверх
                slices.isEmpty() -> maxOf(fits, 1)  // больше страницы: делим как есть
                else -> fits
            }
            if (take > 0) {
                put(piece, line, line + take)
                line += take
                if (line < piece.lines) close()
                continue
            }
            val heads = slices.takeLastWhile { it.piece.heading }
            if (heads.size == slices.size) {
                close()
                continue
            }
            slices = slices.dropLast(heads.size).toMutableList()
            close()
            heads.forEach { put(it.piece, it.from, it.to) }
        }
    }
    close()
    if (pages.isEmpty()) {
        val at = Place(pieces.firstOrNull()?.block ?: 0)
        pages += Page(emptyList(), at, Place(at.block + 1))
    }
    return pages
}

private fun page(slices: List<Slice>): Page {
    val first = slices.first()
    val last = slices.last()
    val end = if (last.to < last.piece.lines) Place(last.piece.block, last.piece.start(last.to)) else Place(last.piece.block + 1)
    return Page(slices, Place(first.piece.block, first.piece.start(first.from)), end)
}
