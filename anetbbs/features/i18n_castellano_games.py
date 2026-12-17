"""Text shown by the browser games, separate from saved game data."""

# Messages are selected by key. Labels are looked up at display time by their
# original spelling, so save slots and game data retain their existing values.
GAME_TEXT = {
    'darkforces': {
        'messages': {
            'sector_intro': (
                "Sector {sector}/{total}: {name}",
                "Sector {sector}/{total}: {name}",
            ),
            'sector_cleared': (
                "{name} — Cleared",
                "{name} — Superado",
            ),
            'sector_parts': (
                "Parts recovered this sector: {parts}",
                "Piezas recuperadas en este sector: {parts}",
            ),
            'sector_stats': (
                "Sysop level: {level} · Total BBS parts: {parts}",
                "Nivel de SysOp: {level} · Piezas totales de la BBS: {parts}",
            ),
            'sector_secrets': (
                "Secrets found: {found}/{total}",
                "Secretos descubiertos: {found}/{total}",
            ),
            'finish': (
                "Finish",
                "Terminar",
            ),
            'next_sector': (
                "Next Sector →",
                "Siguiente sector →",
            ),
            'victory': (
                "The Middleman is out of business. Every store on his list is back in honest hands — and your BBS has never had a better parts supply.",
                "El Intermediario se ha quedado sin negocio. Todas las tiendas de su lista han vuelto a buenas manos y tu BBS tiene más piezas de repuesto que nunca.",
            ),
            'final_level': (
                "Final sysop level: {level}",
                "Nivel final de SysOp: {level}",
            ),
            'final_parts': (
                "Total BBS parts recovered: {parts}",
                "Total de piezas recuperadas para la BBS: {parts}",
            ),
            'final_kills': (
                "Total kills: {kills}",
                "Enemigos eliminados: {kills}",
            ),
            'death': (
                "You're not out of the game — respawning at the start of {name} with your sysop level and gear intact.",
                "Sigues en la partida. Volverás al principio de {name} con tu nivel de SysOp y tu equipo intactos.",
            ),
            'slot': (
                "Slot {slot}",
                "Partida {slot}",
            ),
            'slot_info': (
                "{name} · Lvl {level}",
                "{name} · Nivel {level}",
            ),
            'empty_slot': (
                "Empty",
                "Vacía",
            ),
            'laptop': (
                "ANetDarkForces Field Terminal v1.0\n------------------------------------------\nSECTOR:    {name}\nSYSOP LVL: {level}   XP: {xp}\nHP:        {hp}/{maxHp}\nARMOR:     {armor}/{maxArmor}\n\nBBS PARTS RECOVERED: {parts}  (run total: {partsTotal})\nKILLS: {kills}   DEATHS: {deaths}\nSECRETS THIS SECTOR: {found}/{total}\nACCESS CARDS: {cards}\n\nLOADOUT:\n{weapons}\n\n[connection secure -- TAB or ESC to stow]",
                "Terminal de campo ANetDarkForces v1.0\n------------------------------------------\nSECTOR:    {name}\nNIV. SYSOP: {level}   EXP: {xp}\nSALUD:     {hp}/{maxHp}\nARMADURA:  {armor}/{maxArmor}\n\nPIEZAS DE LA BBS RECUPERADAS: {parts}  (total de la partida: {partsTotal})\nENEMIGOS ELIMINADOS: {kills}   MUERTES: {deaths}\nSECRETOS DE ESTE SECTOR: {found}/{total}\nTARJETAS DE ACCESO: {cards}\n\nEQUIPO:\n{weapons}\n\n[conexión segura. Pulsa TAB o ESC para guardar]",
            ),
            'no_cards': (
                "none",
                "ninguna",
            ),
            'inf': (
                "INF",
                "INF",
            ),
            'max': (
                " (MAX)",
                " (MÁX.)",
            ),
            'enemy_turns': (
                "{enemy} turns on {target}!",
                "¡{enemy} ataca a {target}!",
            ),
            'enemy_down': (
                "{enemy} is down! The exit is unlocked.",
                "¡{enemy} ha caído! La salida está desbloqueada.",
            ),
            'level_up': (
                "Level up! You're now level {level}.",
                "¡Subes de nivel! Ya estás en el nivel {level}.",
            ),
            'enemy_detonates': (
                "{enemy} detonates!",
                "¡{enemy} explota!",
            ),
            'respawn': (
                "You went down. Respawning at the last checkpoint...",
                "Has caído. Volviendo al último punto de control…",
            ),
            'barrel_detonates': (
                "Barrel detonates!",
                "¡El barril explota!",
            ),
            'door_locked': (
                "Locked. Needs a {card} access card.",
                "Cerrado. Hace falta la tarjeta de acceso {card}.",
            ),
            'matching_card': (
                "matching",
                "correspondiente",
            ),
            'vault_open': (
                "Vault door unlocks.",
                "La puerta de la cámara acorazada se desbloquea.",
            ),
            'secret_found': (
                "Found a secret!",
                "¡Has descubierto un secreto!",
            ),
            'security_door': (
                "Security door opens.",
                "La puerta de seguridad se abre.",
            ),
            'dispenser_recharging': (
                "Dispenser recharging...",
                "El dispensador se está recargando…",
            ),
            'ammo_full': (
                "Ammo dispenser: already full.",
                "Dispensador de munición. Ya tienes el máximo.",
            ),
            'ammo_refilled': (
                "Ammo dispenser: topped up.",
                "Dispensador de munición. Munición repuesta.",
            ),
            'pickup_health': (
                "Picked up {item} (+{amount} HP).",
                "Has recogido {item} (+{amount} de salud).",
            ),
            'pickup_armor': (
                "Picked up {item} (+{amount} armor).",
                "Has recogido {item} (+{amount} de armadura).",
            ),
            'pickup': (
                "Picked up {item}.",
                "Has recogido {item}.",
            ),
            'new_weapon': (
                "New weapon: {weapon}!",
                "¡Nueva arma: {weapon}!",
            ),
            'part_found': (
                "Found a {item}! ({parts} this run)",
                "¡Has encontrado {item}! ({parts} en esta partida)",
            ),
            'exit_sealed': (
                "The exit is sealed. Deal with whoever is really in charge here first.",
                "La salida está sellada. Primero ocúpate de quien manda aquí.",
            ),
            'game_saved': (
                "Game saved.",
                "Partida guardada.",
            ),
            'game_loaded': (
                "Game loaded.",
                "Partida cargada.",
            ),
            'no_save': (
                "No save in that slot.",
                "No hay ninguna partida guardada aquí.",
            ),
        },
        'labels': {
            'weapon_solder': (
                "Solder Gun",
                "Pistola de soldar",
            ),
            'weapon_static': (
                "Static Shotgun",
                "Escopeta estática",
            ),
            'weapon_emp': (
                "EMP Launcher",
                "Lanzador PEM",
            ),
            'weapon_overclock': (
                "Overclock Cannon",
                "Cañón de sobrecarga",
            ),
            'weapon_multitool': (
                "Multitool",
                "Multiherramienta",
            ),
            'weapon_packetspray': (
                "Packet Spray",
                "Ráfaga de paquetes",
            ),
            'weapon_debugger': (
                "Long-Range Debugger",
                "Depurador de largo alcance",
            ),
            'enemy_scalper': (
                "Scalper",
                "Reventa",
            ),
            'enemy_goon': (
                "Store Goon",
                "Matón de la tienda",
            ),
            'enemy_guard': (
                "Security Guard",
                "Guardia de seguridad",
            ),
            'enemy_tech': (
                "Rogue Tech",
                "Técnico renegado",
            ),
            'enemy_drone': (
                "Overclocked Drone",
                "Dron sobreacelerado",
            ),
            'enemy_turret': (
                "Security Camera Turret",
                "Torreta de vigilancia",
            ),
            'enemy_shieldtech': (
                "Riot Tech",
                "Técnico antidisturbios",
            ),
            'enemy_middleman': (
                "The Middleman",
                "El Intermediario",
            ),
            'item_spare_battery': (
                "Spare Battery",
                "batería de repuesto",
            ),
            'item_ups': (
                "UPS Battery Pack",
                "batería de SAI",
            ),
            'item_armor': (
                "Static Vest",
                "chaleco antiestático",
            ),
            'item_shells': (
                "Discharge Cells",
                "celdas de descarga",
            ),
            'item_cells': (
                "EMP Cells",
                "celdas PEM",
            ),
            'item_cores': (
                "Overclock Cores",
                "núcleos de sobrecarga",
            ),
            'item_rounds': (
                "Data Rounds",
                "cartuchos de datos",
            ),
            'item_scopes': (
                "Scope Charges",
                "cargas del visor",
            ),
            'item_part': (
                "BBS Part",
                "una pieza de la BBS",
            ),
            'item_red_card': (
                "Red Access Card",
                "tarjeta de acceso roja",
            ),
            'item_blue_card': (
                "Blue Access Card",
                "tarjeta de acceso azul",
            ),
            'item_gold_card': (
                "Gold Access Card",
                "tarjeta de acceso dorada",
            ),
            'card_red': (
                "red",
                "roja",
            ),
            'card_blue': (
                "blue",
                "azul",
            ),
            'card_gold': (
                "gold",
                "dorada",
            ),
            'card_red_short': (
                "RED",
                "ROJA",
            ),
            'card_blue_short': (
                "BLUE",
                "AZUL",
            ),
            'card_gold_short': (
                "GOLD",
                "DORADA",
            ),
            'sector_1': (
                "ByteMart Warehouse",
                "Almacén de ByteMart",
            ),
            'sector_2': (
                "Overclock Alley Pawn Shop",
                "Casa de empeños del callejón Overclock",
            ),
            'sector_3': (
                "NetCafe Hideout",
                "Escondite del cibercafé",
            ),
            'sector_4': (
                "CircuitSide Outlet",
                "Tienda de CircuitSide",
            ),
            'sector_5': (
                "TechBarn Superstore",
                "Gran almacén de TechBarn",
            ),
            'sector_6': (
                "The Mainframe Megastore",
                "Megatienda Mainframe",
            ),
            'sector_7': (
                "Datastream Distribution Depot",
                "Centro de distribución de Datastream",
            ),
            'sector_8': (
                "The Chip Foundry",
                "Fundición de chips",
            ),
            'sector_9': (
                "The Server Farm",
                "Granja de servidores",
            ),
            'sector_10': (
                "The Middleman's Showroom",
                "Sala de exposición del Intermediario",
            ),
            'intro_1': (
                "First stop: ByteMart's back warehouse. Word is the Dark Forces have been stockpiling parts here since they hit the place last month. Get in, take back what's ours, get out.",
                "Primera parada, el almacén trasero de ByteMart. Dicen que las Fuerzas Oscuras acumulan piezas aquí desde que asaltaron el local el mes pasado. Entra, recupera lo nuestro y sal.",
            ),
            'intro_2': (
                "The pawn shop on Overclock Alley. Cramped aisles, more guards. They know we're coming after ByteMart.",
                "La casa de empeños del callejón Overclock. Pasillos estrechos y más guardias. Después de ByteMart, ya saben que vamos a por ellos.",
            ),
            'intro_3': (
                "A gutted internet cafe two blocks from ByteMart -- the terminals are long dead, but the Dark Forces have been using the back office as a stakeout post. Smaller job. Doesn't mean smaller trouble.",
                "Un cibercafé desvalijado a dos manzanas de ByteMart. Los terminales llevan años apagados, pero las Fuerzas Oscuras usan el despacho del fondo como puesto de vigilancia. Es una misión más pequeña. Los problemas pueden ser igual de grandes.",
            ),
            'intro_4': (
                "Bigger store, bigger crew. CircuitSide's showroom floor is wide open — no cover, no mercy. Techs are running EMP crowd control in here.",
                "Una tienda más grande y una banda más numerosa. La sala de exposición de CircuitSide es diáfana y carece de cobertura. Los técnicos controlan la zona con armas PEM.",
            ),
            'intro_5': (
                "TechBarn's flagship store -- the Dark Forces practically run their whole retail-front operation out of here. Long aisles, lots of angles for an ambush. Watch the endcaps.",
                "La tienda principal de TechBarn. Las Fuerzas Oscuras dirigen desde aquí casi toda su tapadera comercial. Los pasillos largos ofrecen muchos sitios para una emboscada. Vigila los extremos de las estanterías.",
            ),
            'intro_6': (
                "The Mainframe Megastore — the Dark Forces' regional distribution hub. Every part they've stolen this year is stacked in here somewhere. Bigger store, bigger crew, and this is only the halfway point.",
                "La megatienda Mainframe es el centro regional de distribución de las Fuerzas Oscuras. En algún lugar están apiladas todas las piezas que han robado este año. La tienda y su banda son mayores, y aún queda la mitad del camino.",
            ),
            'intro_7': (
                "Past the Megastore, into the depot that actually moves the Dark Forces' stolen hardware around the city. Sealed bay doors between every warehouse block -- expect a fight every time one opens.",
                "Más allá de la megatienda está el depósito desde el que las Fuerzas Oscuras distribuyen el material robado por la ciudad. Hay portones sellados entre las naves. Prepárate para luchar cada vez que se abra uno.",
            ),
            'intro_8': (
                "The foundry that stamps out half the counterfeit parts flooding the district. Heavier crew than anything so far -- this is where the Dark Forces actually make their money.",
                "En esta fundición fabrican la mitad de las piezas falsificadas que circulan por el distrito. Aquí está la banda más fuerte que has visto hasta ahora. Es donde las Fuerzas Oscuras ganan el dinero.",
            ),
            'intro_9': (
                "The Dark Forces' server farm — rows of racked hardware humming in the dark, and the last thing standing between you and the Middleman himself. No more open floors. Every room here was built to slow you down.",
                "La granja de servidores de las Fuerzas Oscuras. Filas de equipos zumban en la oscuridad. Es el último obstáculo antes de llegar al Intermediario. Aquí se acabaron las salas diáfanas. Cada habitación está diseñada para frenarte.",
            ),
            'intro_10': (
                "The penthouse showroom. Marble floors, gold-plated cable trays, and one very smug crime boss who thinks he owns every computer store in the city. Time to change his mind.",
                "La sala de exposición del ático. Suelos de mármol, bandejas de cables chapadas en oro y un jefe criminal convencido de que todas las tiendas de informática de la ciudad son suyas. Es hora de hacerle cambiar de idea.",
            ),
        },
    },
    'meadowlark_valley': {
        'messages': {
            'day': (
                "Day {day}",
                "Día {day}",
            ),
            'npc_happy': (
                "🙂 Happy",
                "🙂 Feliz",
            ),
            'npc_unhappy': (
                "☹️ Unhappy",
                "☹️ Infeliz",
            ),
            'npc_ok': (
                "😐 Doing OK",
                "😐 Está bien",
            ),
            'npc_unemployed': (
                "🔍 Looking for work",
                "🔍 Busca trabajo",
            ),
            'npc_farmer': (
                "🌾 Farmer",
                "🌾 Trabaja en una granja",
            ),
            'npc_employed': (
                "💼 Employed",
                "💼 Tiene empleo",
            ),
            'npc_residence': (
                "🏠 Lives at ({x}, {y})",
                "🏠 Vive en ({x}, {y})",
            ),
            'unlock_population': (
                "Pop {population}+",
                "Pob. {population}+",
            ),
            'empty_category': (
                "Nothing here yet.",
                "Todavía no hay opciones.",
            ),
            'grass': (
                "Grass",
                "Hierba",
            ),
            'residents': (
                "Level {level} · {population}/{capacity} residents",
                "Nivel {level} · {population}/{capacity} habitantes",
            ),
            'growth': (
                "Growth: {growth}%",
                "Crecimiento: {growth}%",
            ),
            'local_happiness': (
                "Happiness here: {happiness}%",
                "Felicidad en esta parcela: {happiness}%",
            ),
            'crime_risk': (
                "Crime risk: {crime}%",
                "Riesgo de delincuencia: {crime}%",
            ),
            'jobs': (
                "Level {level} · {jobs} jobs",
                "Nivel {level} · {jobs} empleos",
            ),
            'farmer': (
                "👨‍🌾 Worked by {name}",
                "👨‍🌾 Cultiva esta parcela {name}",
            ),
            'crop_ripe_staffed': (
                "Ripe — harvested automatically today.",
                "La cosecha está madura y se recogerá hoy automáticamente.",
            ),
            'crop_ripe_unstaffed': (
                "Ripe! Click to harvest (no farmer assigned yet).",
                "¡La cosecha está madura! Pulsa para recogerla. Todavía no hay nadie al cargo.",
            ),
            'crop_growing': (
                "Growing: {stage}/{days} days",
                "En crecimiento: {stage}/{days} días",
            ),
            'power': (
                "⚡ Powered",
                "⚡ Con electricidad",
            ),
            'no_power': (
                "⚡ No power",
                "⚡ Sin electricidad",
            ),
            'water_supply': (
                "💧 Watered",
                "💧 Con agua",
            ),
            'no_water': (
                "💧 No water",
                "💧 Sin agua",
            ),
            'road_access': (
                "🛣 Road access",
                "🛣 Con acceso por carretera",
            ),
            'no_road': (
                "🛣 No road",
                "🛣 Sin acceso por carretera",
            ),
            'land_value': (
                "💲 Land value: {quality} ({value})",
                "💲 Valor del terreno: {quality} ({value})",
            ),
            'land_excellent': (
                "Excellent",
                "Excelente",
            ),
            'land_good': (
                "Good",
                "Bueno",
            ),
            'land_fair': (
                "Fair",
                "Regular",
            ),
            'land_poor': (
                "Poor",
                "Bajo",
            ),
            'tile_occupied': (
                "That tile is already occupied.",
                "Esta parcela ya está ocupada.",
            ),
            'building_unlock': (
                "{name} unlocks at population {population}.",
                "Se desbloquea «{name}» al llegar a {population} habitantes.",
            ),
            'building_cash': (
                "Not enough cash for a {name} (${cost}).",
                "No hay dinero suficiente para construir «{name}» (${cost}).",
            ),
            'slot': (
                "Slot {slot}",
                "Partida {slot}",
            ),
            'slot_info': (
                "Day {day} · Pop {population}",
                "Día {day} · Pob. {population}",
            ),
            'empty_slot': (
                "Empty",
                "Vacía",
            ),
            'game_saved': (
                "Game saved to Slot {slot}.",
                "Partida guardada en el espacio {slot}.",
            ),
            'save_failed': (
                "Save failed — try again.",
                "No se ha podido guardar. Inténtalo otra vez.",
            ),
            'game_loaded': (
                "Game loaded from Slot {slot}.",
                "Has cargado la partida del espacio {slot}.",
            ),
            'slot_blank': (
                "Slot {slot} is empty.",
                "El espacio {slot} está vacío.",
            ),
            'new_game_confirm': (
                "Start a new town? This discards the current one unless saved.",
                "¿Quieres fundar otro pueblo? Si no has guardado el actual, se perderá.",
            ),
            'new_town': (
                "A new town begins in Meadowlark Valley!",
                "¡Nace un nuevo pueblo en Meadowlark Valley!",
            ),
            'welcome': (
                "Welcome to Meadowlark Valley! Build a road out from Town Hall, add a Power Plant and Water Tower, then houses will grow.",
                "¡Te damos la bienvenida a Meadowlark Valley! Traza una carretera desde el ayuntamiento y construye una central eléctrica y una torre de agua para que crezcan las viviendas.",
            ),
            'room_hosted': (
                "Co-op room {code} created — share this code with friends.",
                "Has creado la sala cooperativa {code}. Comparte el código con tus amistades.",
            ),
            'room_joined': (
                "Joined {host}'s co-op room ({code}).",
                "Has entrado en la sala cooperativa de {host} ({code}).",
            ),
            'member_joined': (
                "{username} joined the co-op room.",
                "{username} ha entrado en la sala cooperativa.",
            ),
            'member_left': (
                "{username} left the co-op room.",
                "{username} ha salido de la sala cooperativa.",
            ),
            'host_left': (
                "The host left — co-op session ended.",
                "La persona anfitriona ha salido. La sesión cooperativa ha terminado.",
            ),
            'coop_help': (
                "Host a room and share the code, or join a friend's room, to build the same town together.",
                "Crea una sala y comparte el código, o entra en la sala de alguien para construir un pueblo en común.",
            ),
            'host_room': (
                "Host a Room",
                "Crear una sala",
            ),
            'room_code': (
                "CODE",
                "CÓDIGO",
            ),
            'join_room': (
                "Join",
                "Entrar",
            ),
            'leave_room': (
                "Leave Room",
                "Salir de la sala",
            ),
            'hosting_hint': (
                "Share this code — your town is the shared one everyone builds on.",
                "Comparte este código. Todo el mundo construirá en tu pueblo.",
            ),
            'guest_hint': (
                "You're building on the host's town.",
                "Estás construyendo en el pueblo de la persona anfitriona.",
            ),
            'coop_hosting': (
                "Hosting room {code}.",
                "Has creado la sala {code}.",
            ),
            'coop_joined': (
                "Joined room {code}.",
                "Has entrado en la sala {code}.",
            ),
            'fire_contained': (
                "🔥 A fire broke out near a {name}, but the Fire Station had it contained quickly.",
                "🔥 Ha estallado un incendio cerca de «{name}», pero el parque de bomberos lo ha controlado enseguida.",
            ),
            'fire_damage': (
                "🔥 Fire destroyed a {name}!",
                "🔥 ¡El fuego ha destruido «{name}»!",
            ),
            'fire_advice': (
                "A nearby Fire Station could have helped.",
                "Un parque de bomberos cercano habría ayudado.",
            ),
            'storm': (
                "⛈ A storm rolled through Meadowlark Valley — happiness will dip for a few days.",
                "⛈ Una tormenta ha pasado por Meadowlark Valley. La felicidad bajará durante unos días.",
            ),
            'drought': (
                "☀ A drought has begun — farms will grow more slowly until it passes.",
                "☀ Ha empezado una sequía. Las cosechas crecerán más despacio hasta que pase.",
            ),
            'vandalism': (
                "🚨 A vandalism incident cost the town ${loss}.",
                "🚨 Un acto de vandalismo le ha costado ${loss} al pueblo.",
            ),
            'police_advice': (
                "A Police Station nearby would help.",
                "Una comisaría cercana ayudaría.",
            ),
            'season_begins': (
                "A new season begins: {season}.",
                "Empieza una nueva estación: {season}.",
            ),
            'treasury_low': (
                "The treasury is running dry — raise taxes or slow down construction.",
                "Se está agotando el dinero del ayuntamiento. Sube los impuestos o construye a un ritmo más lento.",
            ),
            'farmer_harvest': (
                "🌾 {farmer} harvested a farm for +${amount}.",
                "🌾 {farmer} ha recogido una cosecha y ha generado +${amount}.",
            ),
            'crop_harvest': (
                "Harvested a farm for +${amount}.",
                "La cosecha ha generado +${amount}.",
            ),
            'history_empty': (
                "Not enough history yet — keep playing!",
                "¡Sigue jugando para tener más datos en el gráfico!",
            ),
        },
        'labels': {
            'season_spring': (
                "Spring",
                "Primavera",
            ),
            'season_summer': (
                "Summer",
                "Verano",
            ),
            'season_fall': (
                "Fall",
                "Otoño",
            ),
            'season_winter': (
                "Winter",
                "Invierno",
            ),
            'building_road': (
                "Road",
                "Carretera",
            ),
            'building_house': (
                "House",
                "Vivienda",
            ),
            'building_shop': (
                "Shop",
                "Comercio",
            ),
            'building_farm': (
                "Farm Plot",
                "Parcela de cultivo",
            ),
            'building_power': (
                "Power Plant",
                "Central eléctrica",
            ),
            'building_water': (
                "Water Tower",
                "Torre de agua",
            ),
            'building_factory': (
                "Factory",
                "Fábrica",
            ),
            'building_mall': (
                "Mall",
                "Centro comercial",
            ),
            'building_clinic': (
                "Clinic",
                "Centro de salud",
            ),
            'building_library': (
                "Library",
                "Biblioteca",
            ),
            'building_school': (
                "School",
                "Escuela",
            ),
            'building_university': (
                "University",
                "Universidad",
            ),
            'building_park': (
                "Park",
                "Parque",
            ),
            'building_police': (
                "Police Station",
                "Comisaría",
            ),
            'building_firestation': (
                "Fire Station",
                "Parque de bomberos",
            ),
            'building_tree': (
                "Tree",
                "Árbol",
            ),
            'building_statue': (
                "Monument",
                "Monumento",
            ),
            'building_stadium': (
                "Stadium",
                "Estadio",
            ),
            'building_townhall': (
                "Town Hall",
                "Ayuntamiento",
            ),
            'desc_road': (
                "Connects zones. Required for growth.",
                "Conecta las zonas. Es necesaria para crecer.",
            ),
            'desc_house': (
                "Residential zone. Grows population when powered, watered, and road-connected.",
                "Zona residencial. Aumenta la población si tiene electricidad, agua y acceso por carretera.",
            ),
            'desc_shop': (
                "Commercial zone. Provides jobs and boosts tax income.",
                "Zona comercial. Genera empleo y aumenta la recaudación.",
            ),
            'desc_farm': (
                "Grows crops over a few days. Employs a farmer who harvests automatically once ripe (or click it yourself if unstaffed). No utilities needed.",
                "Cultiva plantas en pocos días. Si hay alguien a cargo, recogerá la cosecha cuando madure. Si no, pulsa para recogerla. No necesita agua ni electricidad.",
            ),
            'desc_power': (
                "Supplies power in a 6-tile radius.",
                "Suministra electricidad en un radio de 6 parcelas.",
            ),
            'desc_water': (
                "Supplies water in a 6-tile radius.",
                "Suministra agua en un radio de 6 parcelas.",
            ),
            'desc_factory': (
                "Industrial zone. Many jobs, strong tax income, mild happiness penalty nearby.",
                "Zona industrial. Crea muchos empleos y recauda muchos impuestos. Reduce un poco la felicidad en los alrededores.",
            ),
            'desc_mall': (
                "Big commercial zone. Lots of jobs and strong tax income, needs power/water/road like any other zone.",
                "Gran zona comercial. Crea muchos empleos y recauda muchos impuestos. Necesita electricidad, agua y acceso por carretera.",
            ),
            'desc_happiness': (
                "Boosts happiness in a 5-tile radius.",
                "Aumenta la felicidad en un radio de 5 parcelas.",
            ),
            'desc_school': (
                "Boosts happiness and growth rate in a 5-tile radius.",
                "Aumenta la felicidad y acelera el crecimiento en un radio de 5 parcelas.",
            ),
            'desc_university': (
                "A bigger campus — strong happiness and growth-rate boost in a 7-tile radius.",
                "Un campus más grande. Aumenta mucho la felicidad y acelera el crecimiento en un radio de 7 parcelas.",
            ),
            'desc_police': (
                "Lowers crime in a 7-tile radius, plus a small town-wide reduction for every station you build.",
                "Reduce la delincuencia en un radio de 7 parcelas. Cada comisaría también la reduce un poco en todo el pueblo.",
            ),
            'desc_firestation': (
                "Lowers fire risk in a 5-tile radius.",
                "Reduce el riesgo de incendio en un radio de 5 parcelas.",
            ),
            'desc_tree': (
                "Small happiness boost to adjacent tiles. Purely decorative otherwise.",
                "Aumenta un poco la felicidad en las parcelas contiguas. Por lo demás, es decorativo.",
            ),
            'desc_statue': (
                "A grand monument. Big happiness boost, town pride.",
                "Un gran monumento. Aumenta mucho la felicidad y es el orgullo del pueblo.",
            ),
            'desc_stadium': (
                "A grand civic stadium. Very big happiness boost across a 7-tile radius.",
                "Un gran estadio público. Aumenta mucho la felicidad en un radio de 7 parcelas.",
            ),
            'desc_townhall': (
                "The heart of town. Small free power/water/happiness radius (5 tiles).",
                "El corazón del pueblo. Suministra electricidad y agua de forma gratuita y aumenta la felicidad en un radio de 5 parcelas.",
            ),
            'population_10': (
                "Population 10 — Meadowlark Valley is growing!",
                "10 habitantes. ¡Meadowlark Valley está creciendo!",
            ),
            'population_20': (
                "Population 20 — Factories unlocked!",
                "20 habitantes. ¡Ya puedes construir fábricas!",
            ),
            'population_30': (
                "Population 30 — Clinics, Police Stations, and Fire Stations unlocked!",
                "30 habitantes. ¡Ya puedes construir centros de salud, comisarías y parques de bomberos!",
            ),
            'population_50': (
                "Population 50 — Schools and Parks unlocked! Houses can now grow to Level 2.",
                "50 habitantes. ¡Ya puedes construir escuelas y parques! Las viviendas pueden alcanzar el nivel 2.",
            ),
            'population_75': (
                "Population 75 — Libraries unlocked! Shops and Factories can now grow to Level 2!",
                "75 habitantes. ¡Ya puedes construir bibliotecas! Los comercios y las fábricas pueden alcanzar el nivel 2.",
            ),
            'population_100': (
                "Population 100 — Monuments and Malls unlocked! Meadowlark Valley is a real town now.",
                "100 habitantes. ¡Ya puedes construir monumentos y centros comerciales! Meadowlark Valley ya es un pueblo en toda regla.",
            ),
            'population_150': (
                "Population 150 — Universities unlocked! Houses can now grow to Level 3. Thriving Town achieved!",
                "150 habitantes. ¡Ya puedes construir universidades! Las viviendas pueden alcanzar el nivel 3. ¡Tu pueblo es próspero!",
            ),
            'population_200': (
                "Population 200 — Stadiums unlocked! Malls can now grow to Level 2.",
                "200 habitantes. ¡Ya puedes construir estadios! Los centros comerciales pueden alcanzar el nivel 2.",
            ),
            'population_250': (
                "Population 250 — Legendary Valley status! You built something special.",
                "250 habitantes. ¡Tu valle ha alcanzado la categoría de leyenda!",
            ),
        },
    },
}

ES = {
    f'games.{module}.{key}': spanish
    for module, sections in GAME_TEXT.items()
    for entries in sections.values()
    for key, (_source, spanish) in entries.items()
}
