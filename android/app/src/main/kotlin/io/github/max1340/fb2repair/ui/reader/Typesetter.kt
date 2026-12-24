package io.github.max1340.fb2repair.ui.reader

import android.content.res.Resources
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.RectF
import android.graphics.Typeface
import android.graphics.fonts.Font
import android.graphics.fonts.FontFamily
import android.graphics.text.LineBreaker
import android.text.Layout
import android.text.SpannableString
import android.text.Spanned
import android.text.StaticLayout
import android.text.TextPaint
import android.text.style.LeadingMarginSpan
import android.text.style.LineHeightSpan
import android.text.style.MetricAffectingSpan
import android.text.style.ReplacementSpan
import android.text.style.StrikethroughSpan
import android.text.style.StyleSpan
import android.text.style.TypefaceSpan
import android.text.style.UnderlineSpan
import io.github.max1340.fb2repair.R
import io.github.max1340.fb2repair.data.Block
import io.github.max1340.fb2repair.data.BookText
import io.github.max1340.fb2repair.data.Look
import io.github.max1340.fb2repair.data.Mark
import io.github.max1340.fb2repair.data.Picture
import io.github.max1340.fb2repair.data.Spot
import java.util.Locale
import kotlin.math.roundToInt

/** Всё, от чего зависит раскладка: при любом изменении страницы собираются заново. */
data class Sheet(val look: Look, val width: Int, val height: Int, val density: Float, val fontScale: Float)

/** Кусок строки: прямоугольник и линия, на которой стоят буквы. */
class Strip(val left: Float, val top: Float, val right: Float, val bottom: Float, val base: Float) {
    /** Сколько до точки; ноль — она внутри. */
    fun distance(x: Float, y: Float) = maxOf(left - x, x - right, top - y, y - bottom, 0f)
}

/** Блок, готовый к рисованию: текст ([layout]) или картинка ([picture]) размером [width] × [height]. */
class SetBlock(
    override val block: Int,
    val layout: StaticLayout?,
    val left: Int,
    override val before: Int,
    override val after: Int,
    override val heading: Boolean = false,
    override val blank: Boolean = false,
    val picture: Picture? = null,
    val width: Int = 0,
    val height: Int = 0,
    /** Черта между частями текста. */
    val rule: Boolean = false,
    /** Строки растянуты до правого края. */
    private val justified: Boolean = false,
    /** Спорные места в этом блоке. */
    val spots: List<Spot> = emptyList(),
) : Piece {
    override val lines: Int get() = if (blank) 0 else layout?.lineCount ?: 1
    override fun top(line: Int) = layout?.getLineTop(line) ?: if (line == 0) 0 else height
    override fun start(line: Int) = layout?.run { if (line < lineCount) getLineStart(line) else text.length } ?: 0

    /** Где на блоке стоит текст с [start] по [end]: по куску на строку. */
    fun boxes(start: Int, end: Int): List<Strip> {
        val layout = layout ?: return emptyList()
        val until = end.coerceAtMost(layout.text.length)
        if (start >= until) return emptyList()
        return (layout.getLineForOffset(start)..layout.getLineForOffset(until - 1)).map { row ->
            val a = across(layout, row, maxOf(start, layout.getLineStart(row)))
            val b = across(layout, row, minOf(until, layout.getLineVisibleEnd(row)))
            Strip(
                minOf(a, b), layout.getLineTop(row).toFloat(), maxOf(a, b), layout.getLineBottom(row).toFloat(),
                layout.getLineBaseline(row).toFloat(),
            )
        }
    }

    /** Место символа в строке. Layout не учитывает, что пробелы растянуты, поэтому добавка считается здесь. */
    private fun across(layout: StaticLayout, row: Int, offset: Int): Float {
        val text = layout.text
        val from = layout.getLineStart(row)
        val to = layout.getLineVisibleEnd(row)
        if (to <= from) return layout.getPrimaryHorizontal(from)
        // getDesiredWidth прибавил бы к букве ещё и отступ абзаца.
        val pen = TextPaint(layout.paint)
        (text as Spanned).getSpans(to - 1, to, MetricAffectingSpan::class.java).forEach { it.updateMeasureState(pen) }
        val last = layout.getPrimaryHorizontal(to - 1) + pen.measureText(text, to - 1, to)
        val own = if (offset >= to) last else layout.getPrimaryHorizontal(offset)
        val end = layout.getLineEnd(row)
        val spaces = (from until to).count { text[it] == ' ' }
        if (!justified || row == layout.lineCount - 1 || text[end - 1] == '\n' || spaces == 0) return own
        // Строка кончается буквой, только если слово перенесено: тогда в ней есть ещё и дефис.
        val hyphen = if (text[end - 1].isLetter()) layout.paint.measureText("\u2010") else 0f
        val extra = (layout.width - last - hyphen) / spaces
        return own + extra * (from until minOf(offset, to)).count { text[it] == ' ' }
    }
}

/** Превращает блоки книги в строки нужной ширины. Работает в любом потоке. */
class Typesetter(private val text: BookText, val sheet: Sheet, resources: Resources) {

    private val spots = text.spots.filter { it.ranges.isNotEmpty() }.groupBy { it.block }

    private val look = sheet.look
    private val face = if (look.serif) Typeface.SERIF else manrope(resources)
    private val size = look.size * sheet.density * sheet.fontScale
    private val line = (size * LEADING[look.spacing]).roundToInt()
    private val locale = Locale.forLanguageTag(languageOf(text))

    fun part(index: Int): List<Page> = paginate(text.part(index).map(::block), sheet.height).map { page ->
        // Картинка, которой досталась вся страница, стоит посередине.
        val only = page.slices.singleOrNull()?.takeIf { (it.piece as SetBlock).picture != null } ?: return@map page
        Page(listOf(Slice(only.piece, only.from, only.to, (sheet.height - only.height) / 2)), page.start, page.end)
    }

    fun block(index: Int): SetBlock {
        val b = text.blocks[index]
        return when (b.kind) {
            "h" -> set(
                index, scale = when (b.level) { 0 -> 1.5f; 1 -> 1.3f; 2 -> 1.18f; else -> 1.08f }, bold = true, align = "c",
                before = line * 3 / 2, after = line * 3 / 4, heading = true,
            )
            "sub" -> set(index, bold = true, align = "c", before = line * 3 / 4, after = line / 2, heading = true)
            "v" -> set(index, left = 2f, hang = 1f)
            "epi" -> set(index, scale = 0.92f, left = sheet.width * 0.3f / size, italic = true)
            "cite" -> set(index, left = 1.2f, right = 1.2f, justify = true, before = line / 3, after = line / 3)
            "by" -> set(index, scale = 0.92f, italic = true, align = "r", after = line / 2)
            "li" -> set(index, left = (b.level - 1).coerceAtLeast(0) * 1.2f, hang = 1f, justify = true)
            "pre" -> set(index, scale = 0.85f, mono = true)
            "row" -> set(index, scale = 0.92f, before = line / 6, after = line / 6)
            "e" -> SetBlock(index, null, 0, before = line, after = 0, blank = true)
            "hr" -> SetBlock(index, null, sheet.width * 3 / 8, line, line, width = sheet.width / 4, height = sheet.density.roundToInt().coerceAtLeast(1), rule = true)
            "img" -> picture(index, b.picture!!)
            else -> if (b.align.isEmpty()) set(index, first = INDENT, justify = true) else set(index, align = b.align)
        }
    }

    private fun set(
        index: Int, scale: Float = 1f, bold: Boolean = false, italic: Boolean = false, mono: Boolean = false,
        align: String = text.blocks[index].align, first: Float = 0f, left: Float = 0f, right: Float = 0f, hang: Float = 0f,
        justify: Boolean = false, before: Int = 0, after: Int = 0, heading: Boolean = false,
    ): SetBlock {
        val block = text.blocks[index]
        val paint = TextPaint(Paint.ANTI_ALIAS_FLAG or Paint.SUBPIXEL_TEXT_FLAG)
        paint.textSize = size * scale
        paint.textLocale = locale
        val style = when {
            bold && italic -> Typeface.BOLD_ITALIC
            bold -> Typeface.BOLD
            italic -> Typeface.ITALIC
            else -> Typeface.NORMAL
        }
        paint.typeface = if (mono) Typeface.MONOSPACE else if (style == Typeface.NORMAL) face else Typeface.create(face, style)
        val x = (left * size).roundToInt()
        val width = (sheet.width - x - (right * size).roundToInt()).coerceAtLeast(1)
        val body = spanned(block, (line * scale).roundToInt(), paint, width)
        if (first > 0) {
            val end = block.text.indexOf('\n').let { if (it < 0) block.text.length else it + 1 }
            body.setSpan(LeadingMarginSpan.Standard((first * size).roundToInt(), 0), 0, end, Spanned.SPAN_INCLUSIVE_INCLUSIVE)
        }
        if (hang > 0) body.setSpan(LeadingMarginSpan.Standard(0, (hang * size).roundToInt()), 0, body.length, Spanned.SPAN_INCLUSIVE_INCLUSIVE)
        val wide = justify && look.justify && align.isEmpty()
        val layout = StaticLayout.Builder.obtain(body, 0, body.length, paint, width)
            .setIncludePad(false)
            .setUseLineSpacingFromFallbacks(false)
            .setAlignment(
                when (align) {
                    "c" -> Layout.Alignment.ALIGN_CENTER
                    "r" -> Layout.Alignment.ALIGN_OPPOSITE
                    else -> Layout.Alignment.ALIGN_NORMAL
                }
            )
            .setBreakStrategy(if (heading) LineBreaker.BREAK_STRATEGY_BALANCED else LineBreaker.BREAK_STRATEGY_HIGH_QUALITY)
            .setHyphenationFrequency(
                if (look.hyphens && !heading && !mono) Layout.HYPHENATION_FREQUENCY_FULL else Layout.HYPHENATION_FREQUENCY_NONE
            )
            .setJustificationMode(if (wide) LineBreaker.JUSTIFICATION_MODE_INTER_WORD else LineBreaker.JUSTIFICATION_MODE_NONE)
            .build()
        return SetBlock(index, layout, x, before, after, heading, justified = wide, spots = spots[index].orEmpty())
    }

    private fun spanned(block: Block, height: Int, paint: TextPaint, width: Int): SpannableString {
        // Тире не начинает строку: пробел перед ним неразрывный. Длина текста прежняя, поэтому места не сдвигаются.
        val out = SpannableString(block.text.replace(" \u2014", "\u00a0\u2014"))
        val raised = block.marks.filter { it.kind == "sup" }
        for (m in block.marks) {
            val span: Any? = when (m.kind) {
                "i" -> StyleSpan(Typeface.ITALIC)
                "b" -> StyleSpan(Typeface.BOLD)
                "x" -> StrikethroughSpan()
                "m" -> TypefaceSpan("monospace")
                "sup" -> Shifted(-0.36f)
                "sub" -> Shifted(0.14f)
                // Номер сноски стоит выше строки, даже если в книге он набран обычным текстом.
                "n" -> if (raised.any { it.start < m.end && m.start < it.end }) null else Shifted(-0.36f)
                "a", "u" -> UnderlineSpan()
                "g" -> m.picture?.let { InlinePicture(it, sheet.density, width, paint.textSize) }
                else -> null
            }
            if (span != null) out.setSpan(span, m.start, m.end.coerceAtMost(out.length), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
        }
        val fm = paint.fontMetricsInt
        val descent = (height - (fm.descent - fm.ascent)) / 2 + fm.descent
        out.setSpan(Leading(descent - height, descent), 0, out.length, Spanned.SPAN_INCLUSIVE_INCLUSIVE)
        return out
    }

    private fun picture(index: Int, p: Picture): SetBlock {
        val space = line / 2
        // Одна на странице, например обложка: занимает её целиком. Остальные крупнее своего размера не делаем.
        val alone = text.partOf(index).let { text.part(it).all { i -> text.blocks[i].kind in ALONE } }
        val width = if (alone) sheet.width.toFloat() else minOf(p.width * sheet.density, sheet.width.toFloat())
        val scale = minOf(width / p.width, sheet.height / p.height.toFloat())
        val w = (p.width * scale).roundToInt().coerceAtLeast(1)
        val h = (p.height * scale).roundToInt().coerceAtLeast(1)
        return SetBlock(index, null, (sheet.width - w) / 2, space, space, picture = p, width = w, height = h)
    }

    companion object {
        private const val INDENT = 1.4f
        private val LEADING = floatArrayOf(1.35f, 1.55f, 1.8f)
        private val ALONE = setOf("img", "e")

        /** Язык переносов. Указанному в файле верим, только если он подходит к буквам книги. */
        internal fun languageOf(text: BookText): String {
            var cyrillic = 0
            var latin = 0
            for (block in text.blocks) {
                for (ch in block.text) when (ch) {
                    in 'а'..'я', in 'А'..'Я', 'ё', 'і', 'ї', 'є', 'ў' -> cyrillic++
                    in 'a'..'z', in 'A'..'Z' -> latin++
                }
                if (cyrillic + latin > 4000) break
            }
            val own = text.language.lowercase().take(2)
            return when {
                cyrillic > latin -> if (own in CYRILLIC) own else "ru"
                latin > 0 -> if (own.isNotEmpty() && own !in CYRILLIC) own else "en"
                else -> own.ifEmpty { "ru" }
            }
        }

        private val CYRILLIC = setOf("ru", "uk", "be", "bg", "sr", "mk", "mn", "kk")

        private var sans: Typeface? = null

        private fun manrope(resources: Resources): Typeface = sans ?: Typeface.CustomFallbackBuilder(
            FontFamily.Builder(Font.Builder(resources, R.font.manrope_regular).build())
                .addFont(Font.Builder(resources, R.font.manrope_bold).setWeight(700).build()).build()
        ).setSystemFallback("sans-serif").build().also { sans = it }
    }
}

/** Одинаковая высота строк: сноски, курсив и запасные шрифты её не меняют. */
private class Leading(private val ascent: Int, private val descent: Int) : LineHeightSpan {
    override fun chooseHeight(text: CharSequence, start: Int, end: Int, spanstartv: Int, lineHeight: Int, fm: Paint.FontMetricsInt) {
        val pictures = (text as? Spanned)?.getSpans(start, end, InlinePicture::class.java).orEmpty()
        fm.ascent = minOf(ascent, pictures.minOfOrNull { -it.height } ?: 0)
        fm.descent = descent
        fm.top = fm.ascent
        fm.bottom = fm.descent
    }
}

/** Верхний или нижний индекс: мельче и сдвинут на [shift] высоты шрифта. */
private class Shifted(private val shift: Float) : MetricAffectingSpan() {
    override fun updateDrawState(paint: TextPaint) = apply(paint)
    override fun updateMeasureState(paint: TextPaint) = apply(paint)

    private fun apply(paint: TextPaint) {
        paint.baselineShift += (paint.textSize * shift).roundToInt()
        paint.textSize *= 0.68f
    }
}

/** Небольшая картинка посреди строки, например формула или значок. */
private class InlinePicture(private val picture: Picture, density: Float, width: Int, textSize: Float) : ReplacementSpan() {
    private val scale = minOf(density, width / picture.width.toFloat(), textSize * 8 / picture.height)
    val height = (picture.height * scale).roundToInt()
    private val bitmap by lazy { BitmapFactory.decodeFile(picture.file) }

    override fun getSize(paint: Paint, text: CharSequence, start: Int, end: Int, fm: Paint.FontMetricsInt?) =
        (picture.width * scale).roundToInt()

    override fun draw(canvas: Canvas, text: CharSequence, start: Int, end: Int, x: Float, top: Int, y: Int, bottom: Int, paint: Paint) {
        bitmap?.let { canvas.drawBitmap(it, null, RectF(x, y - height.toFloat(), x + picture.width * scale, y.toFloat()), paint) }
    }
}

/** Картинка занимает почти весь экран, как обложка: мимо неё не попасть, поэтому касание остаётся меню. */
fun SetBlock.fills(screen: Int) = picture != null && height > screen * 0.6f

/** Касание книги: ссылка, сноска, картинка или спорная правка. */
sealed interface Touch {
    class Link(val mark: Mark) : Touch
    class Image(val picture: Picture) : Touch
    class Edit(val id: String) : Touch
}

/**
 * Что стоит под пальцем: ([x], [y]) отсчитываются от угла блока, [reach] — на сколько можно промахнуться,
 * [marks] — подчёркнутые правки.
 */
fun SetBlock.touch(source: Block, x: Float, y: Float, reach: Float, marks: Set<String>): Touch? {
    picture?.let { return if (x in left.toFloat()..(left + width).toFloat() && y in 0f..height.toFloat()) Touch.Image(it) else null }
    val at = x - left
    fun miss(start: Int, end: Int) = boxes(start, end).minOfOrNull { it.distance(at, y) } ?: Float.MAX_VALUE
    val links = source.marks.filter { it.kind == "n" || it.kind == "a" || it.kind == "u" }.map { Touch.Link(it) to miss(it.start, it.end) }
    val edits = spots.filter { it.edit in marks }.map { spot -> Touch.Edit(spot.edit) to spot.ranges.minOf { miss(it.first, it.last + 1) } }
    // Слово крупнее номера сноски, а рядом с ним касаются, чтобы открыть меню.
    return (links.filter { it.second <= reach } + edits.filter { it.second <= reach / 2 }).minByOrNull { it.second }?.first
}
