"""Spanish labels used across GKS and in account notifications."""

ES = {
    'admin.hub.tool.admin.newsletter.description': 'Enviar un mensaje privado a las cuentas activas y verificadas',
    'admin.hub.tool.admin.newsletter.label': 'Comunicados',
    'admin.daily.empty_newsletters': 'Aún no se han enviado comunicados.',
    'admin.daily.newsletter_confirm': '¿Enviar este comunicado por mensaje privado a todas las cuentas activas y verificadas?',
    'admin.daily.newsletter_help': 'Envía un mensaje privado dentro de la BBS a todas las cuentas activas y verificadas.',
    'admin.daily.send_all': 'Enviar comunicado',
    'admin.daily.sent_newsletters': 'Comunicados enviados',
    'admin.notice.newsletter_sent': 'Comunicado enviado a {n} usuarios.',
    'ui.heading.sysop_newsletter': 'Comunicados',
    'nav.main_navigation': 'Navegación principal',
    'nav.internet_mail': 'Correo de Internet',
    'nav.setup_internet_mail': 'Configurar el correo de Internet',
    'admin.notice.cannot_delete_self': 'No puedes eliminar tu propia cuenta.',
    'notification.mention': '{sender} te ha mencionado',
    'notification.subscription': 'Nueva publicación en {board}',
    'notification.reply': '{sender} ha respondido a tu publicación',
    'notification.pm': 'Nuevo mensaje privado de {sender}',
    'notification.netmail': 'Netmail de {sender}',
    'game.tetris.over': 'FIN DE LA PARTIDA',
    'game.tetris.score': 'Puntuación:',
    'game.tetris.record': 'Récord:',
    'game.tetris.restart': 'Volver a jugar',
    'mail.lockout.subject': 'Recuperación de contraseña bloqueada temporalmente',
    'mail.lockout.title': 'Recuperación de contraseña bloqueada',
    'mail.lockout.body': (
        'Se han dado varias respuestas incorrectas a tu pregunta de seguridad. '
        'La recuperación por pregunta de seguridad se ha suspendido durante una hora. '
        'Si no has sido tú, considera cambiar la contraseña y las respuestas de seguridad.'
    ),
    'mail.address_changed.subject': 'Ha cambiado la dirección de correo de tu cuenta',
    'mail.address_changed.body': (
        'La dirección de correo de la cuenta {username} ha cambiado de {old} a {new}. '
        'Si no has hecho este cambio, ponte en contacto con el SysOp y cambia la contraseña.'
    ),
    'mail.welcome.subject': '¡Te damos la bienvenida a {bbs}!',
    'mail.welcome.body': (
        '¡Te damos la bienvenida a {bbs}, {name}!\n\n'
        'Empieza con el recorrido de un minuto: /tour\n\n'
        'Algunas secciones para empezar:\n'
        '  • Herramientas → Estadísticas: consulta la actividad de la BBS\n'
        '  • Herramientas → Boletines: lee los avisos públicos del SysOp\n'
        '  • Herramientas → Calendario: consulta los próximos eventos\n'
        '  • Chat → MRC o IRC: conversa en directo con otros usuarios\n'
        '  • Centro de juegos: juega a los títulos propios y a los externos\n'
        '  • Perfil → Editar: elige tu frase de firma y tus alias\n\n'
        '¿Necesitas ayuda? Responde a este mensaje y lo leeré. — SysOp'
    ),
    'registry.verify_mail.subject': 'Confirma el registro de {host} en la federación ANetBBS',
    'registry.verify_mail.body': (
        'Se acaba de registrar {name} ({host}) en este concentrador. Abre el enlace para '
        'confirmar que controlas esta dirección de correo. Después, el SysOp revisará '
        'la entrada para incluirla en anetbbs.lst.\n\n{link}\n\n'
        'Si no lo has solicitado, puedes ignorar este mensaje.'
    ),
    'registry.rekey_mail.subject': 'Confirma el nuevo registro de {host}',
    'registry.rekey_mail.body': (
        'Alguien ha pedido volver a registrar {host} sin su clave actual desde {ip}. '
        'Si has sido tú, por ejemplo tras reinstalar, confirma aquí y reinicia tu BBS '
        'en un plazo de 24 horas.\n\n{link}\n\n'
        'Si no has sido tú, ignora el mensaje. La clave seguirá igual.'
    ),
    'registry.rekey.unknown': 'Enlace no reconocido',
    'registry.confirm': 'Confirmar',
    'registry.rekey.unusable': 'Ha caducado, ya se usó o nunca existió.',
    'registry.rekey.confirm': 'Confirma el nuevo registro de {host}',
    'registry.rekey.source': 'La solicitud se hizo desde {ip}.',
    'registry.rekey.confirmed': 'Solicitud confirmada',
    'registry.rekey.next': '{host} recibirá una clave nueva al registrarse desde {ip} en las próximas 24 horas.',
    'registry.verify.unknown': 'Código no reconocido',
    'registry.verify.unusable': 'Ya se usó para verificar el correo, ha caducado o nunca existió.',
    'registry.verify.confirm': 'Confirma el correo de contacto de {host}',
    'registry.verify.verified': 'Correo de contacto verificado',
    'registry.verify.pending': '{host} espera la aprobación del SysOp para entrar en anetbbs.lst.',
    'registry.verify.unknown_sysop': 'SysOp desconocido',
    'registry.verify.notify_title': 'Registro MSP: {host} ha verificado su correo y espera aprobación',
    'registry.verify.notify_body': (
        '{name} ({sysop}), en {host}, ha verificado su correo de contacto '
        'y espera aprobación para entrar en el registro de la federación.'
    ),
    'registry.verify.sysop_subject': 'Federación ANetBBS: {host} quiere incorporarse',
    'registry.verify.review_at': 'Revisa la solicitud en {url}',
}
