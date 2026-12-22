# Имена классов оставляем: по журналу ошибки сразу видно место, и ничего не нужно расшифровывать.
-dontobfuscate

# Эти методы вызывает Python по имени, R8 таких вызовов не видит.
-keep class io.github.max1340.fb2repair.engine.KeyVault { public *; }
-keep class com.chaquo.python.** { *; }