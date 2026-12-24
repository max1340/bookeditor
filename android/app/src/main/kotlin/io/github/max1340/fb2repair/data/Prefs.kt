package io.github.max1340.fb2repair.data

import android.app.UiModeManager
import android.content.Context
import android.os.Build
import androidx.core.content.edit
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow

enum class ThemeChoice { Light, Dark, System }

enum class ShelfOrder { Author, Title, New }

/** Как показана полка: порядок книг и вид — список или обложки. */
data class ShelfLook(val order: ShelfOrder = ShelfOrder.Author, val covers: Boolean = false)

/** В каком формате сохранять готовые книги. */
enum class OutputChoice {
    Source, Fb2, Epub;

    /** Формат результата для исходника [ext]; движок пишет только FB2 и EPUB. */
    fun of(ext: String): String = when (this) {
        Source -> if (ext.equals("EPUB", ignoreCase = true)) "EPUB" else "FB2"
        Fb2 -> "FB2"
        Epub -> "EPUB"
    }
}

/** Вид текста при чтении. [spacing] и [margins] — 0, 1 или 2: от плотного к просторному. */
data class Look(
    val size: Int = 18,
    val serif: Boolean = true,
    val spacing: Int = 1,
    val margins: Int = 1,
    val justify: Boolean = true,
    val hyphens: Boolean = true,
    val scroll: Boolean = false,
    val volumeKeys: Boolean = true,
    /** Чистый текст: спорные места не подчёркнуты. */
    val clean: Boolean = false,
) {
    companion object {
        val SIZES = 12..36
    }
}

/** Выбор пользователя, о котором движку знать не нужно. */
class Prefs(private val context: Context) {

    private val file = context.getSharedPreferences("app", Context.MODE_PRIVATE)
    private val themeState = MutableStateFlow(read("theme", ThemeChoice.Light))
    private val outputState = MutableStateFlow(read("output", OutputChoice.Source))

    private val lookState = MutableStateFlow(readLook())
    private val tipState = MutableStateFlow(file.getBoolean("read_tip", true))

    private val shelfState = MutableStateFlow(ShelfLook(read("shelf_order", ShelfOrder.Author), file.getBoolean("shelf_covers", false)))

    val theme: StateFlow<ThemeChoice> = themeState
    val shelf: StateFlow<ShelfLook> = shelfState
    val look: StateFlow<Look> = lookState

    /** Показывать ли в книге подсказку, как исправить абзац. */
    val tip: StateFlow<Boolean> = tipState
    val output: StateFlow<OutputChoice> = outputState

    init {
        applyNightMode()
    }

    fun setTheme(value: ThemeChoice) {
        themeState.value = value
        file.edit { putString("theme", value.name) }
        applyNightMode()
    }

    fun setOutput(value: OutputChoice) {
        outputState.value = value
        file.edit { putString("output", value.name) }
    }

    fun setShelf(value: ShelfLook) {
        shelfState.value = value
        file.edit { putString("shelf_order", value.order.name).putBoolean("shelf_covers", value.covers) }
    }

    fun setLook(value: Look) {
        lookState.value = value
        file.edit {
            putInt("read_size", value.size).putBoolean("read_serif", value.serif)
            putInt("read_spacing", value.spacing).putInt("read_margins", value.margins)
            putBoolean("read_justify", value.justify).putBoolean("read_hyphens", value.hyphens)
            putBoolean("read_scroll", value.scroll).putBoolean("read_volume", value.volumeKeys)
            putBoolean("read_clean", value.clean)
        }
    }

    /** Абзац удалось выбрать, значит подсказка своё дело сделала. */
    fun forgetTip() {
        if (!tipState.value) return
        tipState.value = false
        file.edit { putBoolean("read_tip", false) }
    }

    private fun readLook() = Look().let { d ->
        Look(
            size = file.getInt("read_size", d.size).coerceIn(Look.SIZES), serif = file.getBoolean("read_serif", d.serif),
            spacing = file.getInt("read_spacing", d.spacing).coerceIn(0, 2), margins = file.getInt("read_margins", d.margins).coerceIn(0, 2),
            justify = file.getBoolean("read_justify", d.justify), hyphens = file.getBoolean("read_hyphens", d.hyphens),
            scroll = file.getBoolean("read_scroll", d.scroll), volumeKeys = file.getBoolean("read_volume", d.volumeKeys),
            clean = file.getBoolean("read_clean", d.clean),
        )
    }

    /** Экран запуска рисует система, поэтому о выборе темы нужно сказать и ей. */
    private fun applyNightMode() {
        if (Build.VERSION.SDK_INT < 31) return
        context.getSystemService(UiModeManager::class.java).setApplicationNightMode(
            when (themeState.value) {
                ThemeChoice.Light -> UiModeManager.MODE_NIGHT_NO
                ThemeChoice.Dark -> UiModeManager.MODE_NIGHT_YES
                ThemeChoice.System -> UiModeManager.MODE_NIGHT_AUTO
            }
        )
    }

    private inline fun <reified T : Enum<T>> read(key: String, default: T): T {
        val saved = file.getString(key, null)
        return enumValues<T>().firstOrNull { it.name == saved } ?: default
    }
}
