package io.github.max1340.fb2repair.data

import android.content.ContentResolver
import android.content.Context
import android.net.Uri
import android.provider.DocumentsContract
import android.provider.OpenableColumns
import android.util.Log
import java.io.File
import java.io.IOException
import java.util.UUID
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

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

    /** Кладёт [books] (файл и имя копии) в папку [tree]. Уже лежащие там копии пропускает, чужие файлы не заменяет. */
    suspend fun writeAll(books: List<Pair<File, String>>, tree: Uri, onStep: suspend (done: Int) -> Unit): Copied = withContext(Dispatchers.IO) {
        val resolver = context.contentResolver
        val folder = DocumentsContract.getTreeDocumentId(tree)
        val parent = DocumentsContract.buildDocumentUriUsingTree(tree, folder)
        val known = HashSet<Pair<String, Long>>()
        resolver.query(
            DocumentsContract.buildChildDocumentsUriUsingTree(tree, folder),
            arrayOf(DocumentsContract.Document.COLUMN_DISPLAY_NAME, DocumentsContract.Document.COLUMN_SIZE), null, null, null,
        )?.use { while (it.moveToNext()) known += plainName(it.getString(0).orEmpty()) to it.getLong(1) }
        var copied = 0
        var failed = 0
        books.forEachIndexed { i, (file, name) ->
            if (known.add(name to file.length())) {
                var target: Uri? = null
                try {
                    // Общий тип: к незнакомому FB2 проводник дописал бы своё расширение.
                    target = DocumentsContract.createDocument(resolver, parent, "application/octet-stream", name) ?: throw IOException("no document")
                    write(file, target)
                    copied++
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    Log.w("Importer", "save all", e)
                    failed++
                    // Недописанный файл выглядел бы как книга.
                    target?.let { runCatching { DocumentsContract.deleteDocument(resolver, it) } }
                }
            }
            onStep(i + 1)
        }
        Copied(copied, failed)
    }

    class Copied(val done: Int, val failed: Int)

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
            val kind = if (file.extension.lowercase() in NAMELESS) bookKind(file) else ""
            return if (kind.isEmpty()) file else File(folder, "${file.nameWithoutExtension}.$kind").also { check(file.renameTo(it)) }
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

        /** Мессенджеры и почта теряют расширение или заменяют его общим. */
        val NAMELESS = setOf("", "bin", "xml", "tmp", "dat")
    }
}

/** Имя копии: «Антон Чехов - Каштанка.fb2», без знаков, которые не принимают файловые системы. */
internal fun copyName(author: String, title: String, file: File): String {
    val name = listOf(author, title).filter { it.isNotBlank() }.joinToString(" - ").ifEmpty { file.nameWithoutExtension }
    // Предел имени — 255 байт, а русская буква занимает два.
    val clean = name.map { if (it < ' ' || it in "/\\:*?\"<>|") ' ' else it }.joinToString("").replace(Regex("\\s+"), " ").trim(' ', '.').take(100)
    return clean.ifEmpty { "book" } + "." + file.extension
}

/** Убирает номер, который проводник дописал к занятому имени: «Песок (1).fb2» — это тоже «Песок.fb2». */
internal fun plainName(name: String) = name.replace(Regex(" ?\\(\\d+\\)(?=\\.[^.]+$)"), "")

/** Что за книга в файле с потерянным расширением: epub, zip, fb2 или пусто. */
internal fun bookKind(file: File): String {
    val head = ByteArray(4096)
    val size = file.inputStream().use { it.read(head) }.coerceAtLeast(0)
    val text = String(head, 0, size, Charsets.ISO_8859_1)
    return when {
        text.startsWith("PK") -> if ("application/epub+zip" in text) "epub" else "zip"
        "<FictionBook" in text.replace("\u0000", "") -> "fb2"
        else -> ""
    }
}
