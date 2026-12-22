package io.github.max1340.fb2repair.data

import android.app.UiModeManager
import android.content.Context
import android.os.Build
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow

enum class ThemeChoice { Light, Dark, System }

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

/** Выбор пользователя, о котором движку знать не нужно. */
class Prefs(private val context: Context) {

    private val file = context.getSharedPreferences("app", Context.MODE_PRIVATE)
    private val themeState = MutableStateFlow(read("theme", ThemeChoice.Light))
    private val outputState = MutableStateFlow(read("output", OutputChoice.Source))

    val theme: StateFlow<ThemeChoice> = themeState
    val output: StateFlow<OutputChoice> = outputState

    init {
        applyNightMode()
    }

    fun setTheme(value: ThemeChoice) {
        themeState.value = value
        file.edit().putString("theme", value.name).apply()
        applyNightMode()
    }

    fun setOutput(value: OutputChoice) {
        outputState.value = value
        file.edit().putString("output", value.name).apply()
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
