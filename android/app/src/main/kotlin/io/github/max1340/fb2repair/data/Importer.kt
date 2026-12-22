package io.github.max1340.fb2repair.data

import android.content.ContentResolver
import android.content.Context
import android.net.Uri
import android.provider.OpenableColumns
import android.util.Log
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File
import java.io.IOException
import java.util.UUID

/** Копирует выбранные и присланные книги во внутреннюю папку: доступ к чужому Uri временный. */
class Importer(private val context: Context) {

    private val root = File(context.filesDir, "imports")

    /** Возвращает скопированные файлы; Uri, которые прочитать не удалось, пропускаются. */
    suspend fun copy(uris: List<Uri>): List<File> = withContext(Dispatchers.IO) {
        uris.mapNotNull { uri -> runCatching { copyOne(uri) }
            .onFailure { Log.w("Importer", "copy failed", it) }.getOrNull() }
    }

    /** Свободное имя для копии книги в другом формате. Вчерашние копии уже отправлены, их убираем. */
    suspend fun placeForCopy(name: String): File = withContext(Dispatchers.IO) {
        val copies = File(context.cacheDir, "copies")
        copies.listFiles().orEmpty().filter { it.lastModified() < System.currentTimeMillis() - DAY_MS }.forEach { it.deleteRecursively() }
        File(File(copies, UUID.randomUUID().toString()).apply { mkdirs() }, name)
    }

    /** Записывает [file] в документ, который создал пользователь. */
    suspend fun write(file: File, target: Uri) = withContext(Dispatchers.IO) {
        val output = context.contentResolver.openOutputStream(target, "wt") ?: throw IOException("no stream")
        output.use { to -> file.inputStream().use { it.copyTo(to) } }
        Unit
    }

    /** Удаляет копии, которые движок не принял. */
    suspend fun discard(files: List<File>) = withContext(Dispatchers.IO) {
        files.forEach { it.parentFile?.deleteRecursively() }
    }

    /** Удаляет копию исходника вместе с книгой; файл пользователя, с которого её сняли, остаётся. */
    suspend fun forget(sourcePath: String) {
        val file = File(sourcePath)
        if (file.parentFile?.parentFile?.canonicalPath == root.canonicalPath) discard(listOf(file))
    }

    private fun copyOne(uri: Uri): File {
        // file:// и собственный провайдер не принимаем: так чужое приложение могло бы
        // подсунуть нам наши же внутренние файлы.
        require(uri.scheme == ContentResolver.SCHEME_CONTENT)
        require(uri.authority?.startsWith(context.packageName) != true)
        val folder = File(root, UUID.randomUUID().toString()).apply { mkdirs() }
        val file = File(folder, displayName(uri))
        try {
            val input = context.contentResolver.openInputStream(uri) ?: throw IOException("no stream")
            input.use { from -> file.outputStream().use { from.copyTo(it) } }
            return file
        } catch (e: Exception) {
            folder.deleteRecursively()
            throw e
        }
    }

    private fun displayName(uri: Uri): String {
        val name = context.contentResolver
            .query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)
            ?.use { if (it.moveToFirst()) it.getString(0) else null }
            ?: uri.lastPathSegment.orEmpty()
        val clean = name.substringAfterLast('/').substringAfterLast('\\')
            .filter { it >= ' ' && it !in ":*?\"<>|" }.trim(' ', '.')
        if (clean.isEmpty()) return "book"
        val ext = clean.substringAfterLast('.', "").take(10)
        val stem = clean.substringBeforeLast('.').take(70)  // предел имени файла — 255 байт
        return if (ext.isEmpty()) stem else "$stem.$ext"
    }

    private companion object {
        const val DAY_MS = 24 * 60 * 60 * 1000L
    }
}
