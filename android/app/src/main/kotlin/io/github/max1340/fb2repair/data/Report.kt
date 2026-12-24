package io.github.max1340.fb2repair.data

import android.content.Context
import android.os.Build
import android.util.Log
import io.github.max1340.fb2repair.engine.KeyVault
import java.io.File
import java.io.IOException
import java.io.RandomAccessFile
import java.time.Instant
import org.json.JSONObject

/** Журнал ошибок приложения и отчёт о проблеме. Сам по себе отчёт никуда не уходит: его отправляет пользователь. */
object Report {
    private const val MAX_OWN = 128 * 1024L
    private const val MAX_ENGINE = 512 * 1024L

    private fun own(context: Context) = File(context.filesDir, "errors.log")

    private fun engine(context: Context) = File(context.filesDir, "FB2RepairStudio/logs/fb2_repair_studio.log")

    /** Записывает причину, по которой приложение закрылось, и отдаёт ошибку системе. */
    fun watch(context: Context) {
        val system = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { thread, error ->
            note(context, "crash in ${thread.name}", error)
            system?.uncaughtException(thread, error)
        }
    }

    @Synchronized
    fun note(context: Context, what: String, error: Throwable) {
        try {
            val file = own(context)
            if (file.length() > MAX_OWN) file.writeText(tail(file, MAX_OWN / 2))
            file.appendText("${Instant.now()} $what\n${Log.getStackTraceString(error)}\n")
        } catch (e: IOException) {
            Log.w("Report", "note", e)
        }
    }

    /** Собирает отчёт в [target]. */
    fun write(context: Context, target: File, version: String, ai: AiState) {
        val text = listOf(
            "FB2 Repair $version",
            "Android ${Build.VERSION.RELEASE} (API ${Build.VERSION.SDK_INT}), ${Build.MANUFACTURER} ${Build.MODEL}, ${Build.SUPPORTED_ABIS.firstOrNull()}",
            "AI: ${ai.provider?.id.orEmpty()} ${ai.model}, connected: ${ai.connected}, ${ai.scenario}, ${ai.tuning}",
            "\n== errors ==\n" + tail(own(context), MAX_OWN),
            "\n== engine ==\n" + tail(engine(context), MAX_ENGINE),
        ).joinToString("\n")
        val keys = JSONObject(KeyVault(context).load() ?: "{}").let { saved -> saved.keys().asSequence().map(saved::getString).toList() }
        target.writeText(mask(text, keys))
    }

    /** Убирает ключи ИИ: сохранённые [keys] — дословно, прежние — по виду. */
    internal fun mask(text: String, keys: List<String>): String {
        val known = keys.filter { it.length >= 6 }.sortedByDescending { it.length }.fold(text) { left, key -> left.replace(key, "***") }
        return Secrets.fold(known) { left, (pattern, shown) -> pattern.replace(left, shown) }
    }

    private val Secrets = listOf(
        Regex("""(Bearer\s+)[\w.~+/=-]+""", RegexOption.IGNORE_CASE) to "$1***",
        Regex("""\bsk-[\w-]{6,}""") to "sk-***",
        Regex("""\bAIza[\w-]{10,}""") to "AIza***",
        Regex("""((?:key|token|authorization)["']?\s*[=:]\s*["']?)[^"'\s,&}]{6,}""", RegexOption.IGNORE_CASE) to "$1***",
    )

    /** Последние [size] байт файла с начала строки. */
    internal fun tail(file: File, size: Long): String {
        if (!file.isFile) return ""
        RandomAccessFile(file, "r").use { from ->
            val skip = (from.length() - size).coerceAtLeast(0)
            from.seek(skip)
            val bytes = ByteArray((from.length() - skip).toInt()).also(from::readFully)
            return String(bytes).let { if (skip > 0) it.substringAfter('\n', "") else it }
        }
    }
}
