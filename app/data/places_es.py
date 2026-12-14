"""Places for the random national pilot (W5): (name, province) in three strata so the sample is not only capitals. Hand-written list; a place CASAFARI
cannot match by name is reported as unresolved and skipped, never guessed. Provinces are written the way CASAFARI's breadcrumbs usually show them."""
CAPITALS = [
    ("Vitoria-Gasteiz", "Álava"), ("Albacete", "Albacete"), ("Alicante", "Alicante"), ("Almería", "Almería"), ("Ávila", "Ávila"), ("Badajoz", "Badajoz"),
    ("Barcelona", "Barcelona"), ("Bilbao", "Vizcaya"), ("Burgos", "Burgos"), ("Cáceres", "Cáceres"), ("Cádiz", "Cádiz"), ("Castellón de la Plana", "Castellón"),
    ("Ciudad Real", "Ciudad Real"), ("Córdoba", "Córdoba"), ("A Coruña", "A Coruña"), ("Cuenca", "Cuenca"), ("Girona", "Girona"), ("Granada", "Granada"),
    ("Guadalajara", "Guadalajara"), ("San Sebastián", "Guipúzcoa"), ("Huelva", "Huelva"), ("Huesca", "Huesca"), ("Jaén", "Jaén"), ("León", "León"),
    ("Lleida", "Lleida"), ("Logroño", "La Rioja"), ("Lugo", "Lugo"), ("Madrid", "Madrid"), ("Málaga", "Málaga"), ("Murcia", "Murcia"), ("Pamplona", "Navarra"),
    ("Ourense", "Ourense"), ("Oviedo", "Asturias"), ("Palencia", "Palencia"), ("Palma", "Baleares"), ("Las Palmas de Gran Canaria", "Las Palmas"),
    ("Pontevedra", "Pontevedra"), ("Salamanca", "Salamanca"), ("Santa Cruz de Tenerife", "Santa Cruz de Tenerife"), ("Santander", "Cantabria"),
    ("Segovia", "Segovia"), ("Sevilla", "Sevilla"), ("Soria", "Soria"), ("Tarragona", "Tarragona"), ("Teruel", "Teruel"), ("Toledo", "Toledo"),
    ("Valencia", "Valencia"), ("Valladolid", "Valladolid"), ("Zamora", "Zamora"), ("Zaragoza", "Zaragoza"),
]
MEDIUM = [
    ("Torrejón de Ardoz", "Madrid"), ("Alcalá de Henares", "Madrid"), ("Getafe", "Madrid"), ("Móstoles", "Madrid"), ("Fuenlabrada", "Madrid"), ("Alcorcón", "Madrid"),
    ("Elche", "Alicante"), ("Torrevieja", "Alicante"), ("Benidorm", "Alicante"), ("Orihuela", "Alicante"), ("Alcoy", "Alicante"), ("Elda", "Alicante"),
    ("Gandía", "Valencia"), ("Sagunto", "Valencia"), ("Torrent", "Valencia"), ("Paterna", "Valencia"), ("Cartagena", "Murcia"), ("Lorca", "Murcia"),
    ("Jerez de la Frontera", "Cádiz"), ("Algeciras", "Cádiz"), ("Marbella", "Málaga"), ("Estepona", "Málaga"), ("Vélez-Málaga", "Málaga"), ("Fuengirola", "Málaga"),
    ("Dos Hermanas", "Sevilla"), ("Alcalá de Guadaíra", "Sevilla"), ("Linares", "Jaén"), ("Motril", "Granada"), ("El Ejido", "Almería"), ("Roquetas de Mar", "Almería"),
    ("Talavera de la Reina", "Toledo"), ("Puertollano", "Ciudad Real"), ("Ponferrada", "León"), ("Gijón", "Asturias"), ("Avilés", "Asturias"), ("Ferrol", "A Coruña"),
    ("Santiago de Compostela", "A Coruña"), ("Vigo", "Pontevedra"), ("Irun", "Guipúzcoa"), ("Getxo", "Vizcaya"), ("Barakaldo", "Vizcaya"), ("Badalona", "Barcelona"),
    ("Sabadell", "Barcelona"), ("Terrassa", "Barcelona"), ("Mataró", "Barcelona"), ("Granollers", "Barcelona"), ("Manresa", "Barcelona"), ("Reus", "Tarragona"),
    ("Figueres", "Girona"), ("Blanes", "Girona"), ("Vila-real", "Castellón"), ("Torrelavega", "Cantabria"), ("Calatayud", "Zaragoza"), ("Ejea de los Caballeros", "Zaragoza"),
    ("Mérida", "Badajoz"), ("Aranjuez", "Madrid"), ("Arrecife", "Las Palmas"), ("Telde", "Las Palmas"), ("Ibiza", "Baleares"), ("Mahón", "Baleares"),
]
SMALL = [
    ("Utebo", "Zaragoza"), ("Villanueva de Gállego", "Zaragoza"), ("Zuera", "Zaragoza"), ("La Almunia de Doña Godina", "Zaragoza"), ("Borja", "Zaragoza"), ("Tarazona", "Zaragoza"),
    ("Monzón", "Huesca"), ("Barbastro", "Huesca"), ("Jaca", "Huesca"), ("Alcañiz", "Teruel"), ("San Ildefonso", "Segovia"), ("Colmenar Viejo", "Madrid"),
    ("Navalcarnero", "Madrid"), ("Requena", "Valencia"), ("Cullera", "Valencia"), ("Xàtiva", "Valencia"), ("Vinaròs", "Castellón"), ("Benicàssim", "Castellón"),
    ("Jávea", "Alicante"), ("Calpe", "Alicante"), ("Dénia", "Alicante"), ("Altea", "Alicante"), ("Villajoyosa", "Alicante"), ("Vera", "Almería"), ("Mojácar", "Almería"),
    ("Almuñécar", "Granada"), ("Loja", "Granada"), ("Nerja", "Málaga"), ("Ronda", "Málaga"), ("Chiclana de la Frontera", "Cádiz"), ("Conil de la Frontera", "Cádiz"),
    ("Tarifa", "Cádiz"), ("Isla Cristina", "Huelva"), ("Aracena", "Huelva"), ("Écija", "Sevilla"), ("Osuna", "Sevilla"), ("Lucena", "Córdoba"), ("Priego de Córdoba", "Córdoba"),
    ("Úbeda", "Jaén"), ("Baeza", "Jaén"), ("Zafra", "Badajoz"), ("Plasencia", "Cáceres"), ("Trujillo", "Cáceres"), ("Illescas", "Toledo"), ("Sonseca", "Toledo"),
    ("Tarancón", "Cuenca"), ("Hellín", "Albacete"), ("Villarrobledo", "Albacete"), ("Mazarrón", "Murcia"), ("Águilas", "Murcia"), ("Astorga", "León"), ("La Bañeza", "León"),
    ("Aranda de Duero", "Burgos"), ("Miranda de Ebro", "Burgos"), ("Béjar", "Salamanca"), ("Medina del Campo", "Valladolid"), ("Benavente", "Zamora"),
    ("Arévalo", "Ávila"), ("Tudela", "Navarra"), ("Estella", "Navarra"), ("Haro", "La Rioja"), ("Calahorra", "La Rioja"), ("Castro-Urdiales", "Cantabria"),
    ("Laredo", "Cantabria"), ("Llanes", "Asturias"), ("Cangas de Onís", "Asturias"), ("Monforte de Lemos", "Lugo"), ("Verín", "Ourense"), ("Cambados", "Pontevedra"),
    ("Sanxenxo", "Pontevedra"), ("Betanzos", "A Coruña"), ("Ribeira", "A Coruña"), ("Roses", "Girona"), ("Palamós", "Girona"), ("Balaguer", "Lleida"),
    ("La Seu d'Urgell", "Lleida"), ("Salou", "Tarragona"), ("Tortosa", "Tarragona"), ("Manacor", "Baleares"), ("Puerto de la Cruz", "Santa Cruz de Tenerife"),
    ("Adeje", "Santa Cruz de Tenerife"),
]
STRATA = {"capital": CAPITALS, "medium": MEDIUM, "small": SMALL}
