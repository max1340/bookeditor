package io.github.max1340.fb2repair.engine

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.AtomicFile
import android.util.Log
import java.io.File
import java.security.GeneralSecurityException
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Ключи ИИ. На диске лежит только шифротекст, сам ключ шифрования не покидает Android Keystore.
 * Методы вызывает mobile_bridge.py.
 */
class KeyVault(context: Context) {

    private val file = AtomicFile(File(context.noBackupFilesDir, "ai-keys.bin"))

    /** null — ключей нет или их нельзя расшифровать: тогда ключ придётся ввести заново. */
    @Suppress("unused")
    fun load(): String? {
        if (!file.baseFile.exists()) return null
        return try {
            val raw = file.readFully()
            val cipher = Cipher.getInstance(TRANSFORMATION)
            cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, raw, 0, IV))
            String(cipher.doFinal(raw, IV, raw.size - IV))
        } catch (e: GeneralSecurityException) {
            Log.w("KeyVault", "saved keys are unreadable", e)
            null
        } catch (e: IllegalArgumentException) {
            Log.w("KeyVault", "saved keys are damaged", e)
            null
        }
    }

    @Suppress("unused")
    fun save(text: String) {
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.ENCRYPT_MODE, key())
        val sealed = cipher.iv + cipher.doFinal(text.toByteArray())
        val out = file.startWrite()
        try {
            out.write(sealed)
            file.finishWrite(out)
        } catch (e: Exception) {
            file.failWrite(out)
            throw e
        }
    }

    private fun key(): SecretKey {
        val store = KeyStore.getInstance(STORE).apply { load(null) }
        (store.getKey(ALIAS, null) as? SecretKey)?.let { return it }
        val spec = KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256)
            .build()
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, STORE).apply { init(spec) }.generateKey()
    }

    private companion object {
        const val STORE = "AndroidKeyStore"
        const val ALIAS = "ai-keys"
        const val TRANSFORMATION = "AES/GCM/NoPadding"
        const val IV = 12
    }
}
