# GKS BBS · Revisión de pantallas pendientes en castellano

Rama `codex/gks-castellano`, sobre `a838b4a6`. Los datos, las cuentas y las peticiones del ensayo son sintéticos. Las bases de los roles son web `4b56066c`, SSH `d1ab81a` y Telnet interno `c2ac3e55`. El recibo de la pasada anterior se conserva en [RECIBO-GKS-CASTELLANO.md](RECIBO-GKS-CASTELLANO.md).

| Pantalla del inventario | Comprobación dirigida |
| --- | --- |
| ANEdit, ANView y tablones | Ayuda del editor, continuar y cancelar, atajos con texto CP437, pie de 79 columnas, lectura de texto Unicode y de mensajes ANSI antiguos. Se contrastan asunto, cabecera y cuerpo. En boletines de archivo se comprueban la ausencia de asunto y el error de lectura. |
| Biblioteca de archivos | Búsqueda sin coincidencias, ficha, archivos pendientes, diagnóstico NAS conocido y desconocido, asunto ausente en mensajes y Echomail. Se comprueba que la privacidad y los datos originales se conservan. |
| Ficha BBS, RSS, libros y marcadores por terminal | Etiquetas y datos externos de la ficha, lector RSS y marca de lectura, paginador y marcador. Los rótulos propios del paginador se traducen en pantalla y se conservan los nombres almacenados. Los detalles de archivo y los errores de PETSCII se comprueban mediante el renderizador. |
| SysOp por terminal | Usuario existente e inexistente, error al intentar desactivar la cuenta activa, edición de tablón y cancelación de borrado. Eventos, RSS, módulos de acceso y webhooks con listas vacías y pobladas, validación de campos y cancelación de borrado. Los comandos de confirmación conservan su forma. |
| MRC y ANetCRAFT por terminal | Ayuda, comandos, error del puente con diagnóstico intacto, mensaje privado, menú de juego, páginas de ayuda, inventario, armadura, horno vacío y en marcha y confirmación de salida. Los identificadores y las teclas se conservan. |
| Ahorcado, Galaga y lector web | Categorías y resultados del Ahorcado, fase superada, puntuación, fin de partida y reinicio de Galaga. Lector con catálogo vacío y poblado, validación, error de búsqueda, texto no disponible, paginación, guardado de progreso y marcadores. Las palabras del Ahorcado y los libros de origen conservan su texto. |
| Control, Pulse, Seguridad, preflight, instalación y módulos | Estados sintéticos y botones, errores, listas y confirmaciones. Seguridad con y sin informe, y comprobación SQLite. Las salidas de procesos y el resumen diagnóstico de la tarea se muestran como llegaron. |
| Importación de áreas y nodos, fsxNet, directorio y publicación social | Candidatos de importación presentes y ausentes, error de configuración, datos recibidos, estado de sondeo y borrador con confirmación. |
| Últimas conexiones, campos personalizados y categorías de archivo | Ayuda del ajuste de cuentas de servicio, tipos de campo y reasignación de categorías. El ejemplo de importación conserva las etiquetas de protocolo. Las cuatro ayudas se verifican en ambos idiomas. |
| Correo y TIC | Buzón y fila con datos, etiqueta de borrado, TIC vacío, estados de registro y detalle con archivo pendiente. Se conservan el mensaje, su autor y los campos de los protocolos. |

## Límites de la revisión

- PETSCII se verifica con el renderizador y datos sintéticos. Queda abierto el recorrido con un cliente o equipo PETSCII real.
- La conexión nativa de MRC a una red real, las campañas completas de ANetCRAFT y la ejecución de transferencias siguen fuera de los recorridos. Se probaron estados concretos del cliente y los juegos. Quedan ramas de mensajes propias de utilidades y pantallas secundarias de estos clientes que necesitan otra comprobación.
- El lector conserva un fallo reproducido en `a838b4a6` al cerrar mientras queda un guardado de progreso diferido. Se comprobó el guardado al mostrar la página y el flujo de marcadores. El cambio actual es de traducción.
- Las pruebas de Administración no reinician servicios, ejecutan comandos de mantenimiento ni envían correo, publicaciones o archivos. El resumen de la tarea manual de Seguridad conserva el idioma del diagnóstico. El asistente externo y los diccionarios del editor conservan sus respuestas y datos.
- Se revisaron HTML, JavaScript y Python. La detección automática de cadenas directas produce candidatos, incluyendo comandos, diagnósticos y datos externos. No demuestra una cobertura del 100 %.

Los resultados completos y sus manifiestos se archivan junto a este recibo en la entrega de revisión.
