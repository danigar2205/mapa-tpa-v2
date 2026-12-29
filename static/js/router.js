/* Mapa TPA v2 — Router SPA (base, fase nucleo).
 *
 * Navegacion INSTANTANEA sin recargar la pagina (como la app actual),
 * pero con URL propia por vista (History API) y boton Atras funcional:
 * cada vista tiene su ruta compartible y al recargar o abrir un enlace
 * profundo el servidor sirve la shell (catch-all en app/__init__.py) y
 * el router resuelve la vista directamente.
 *
 * Rutas (DESIGN.md §2.9):
 *   /                              Inicio
 *   /mapa/:concesion               Mapa en vivo / mapa por concesion
 *   /parada/:concesion/:stopId     Vista Parada
 *   /linea/:concesion/:linea       Vista Linea / Recorrido
 *   /bus/:concesion/:tripId        Vista Bus (detalle de vehiculo)
 *   /paradas                       Buscar paradas y favoritos
 *   /en-vivo                       Autobuses ahora mismo
 *   /mas                           Más (como araMobi): planos, asistente,
 *                                  avisos, datos, calendario y buzón
 *   /datos                         Datos reales del registro de hoy
 *   /planificar                    Planificador de trayectos
 *   /favoritos                     Favoritos y alertas
 *   /localidad/:pueblo             Todas las paradas de un pueblo
 *   /buzon                         Buzon de sugerencias y quejas
 *
 * La fase de interfaz implementa el render de cada vista sobre este
 * router; aqui queda la tabla de rutas, el parseo y la navegacion.
 */
(function () {
  "use strict";

  var RUTAS = [
    { nombre: "inicio", patron: /^\/$/ },
    { nombre: "inicio", patron: /^\/inicio\/?$/ },
    { nombre: "mapa", patron: /^\/mapa\/([A-Za-z0-9]+)\/?$/ },
    // Alias en plural: enlaces a /lineas/T05 (o /lineas/T05/T05-01)
    // deben abrir la concesion/linea, no «Esta direccion no existe».
    { nombre: "mapa", patron: /^\/lineas\/([A-Za-z0-9]+)\/?$/ },
    { nombre: "linea", patron: /^\/lineas\/([A-Za-z0-9]+)\/([^/]+)\/?$/ },
    { nombre: "parada", patron: /^\/parada\/([A-Za-z0-9]+)\/([^/]+)\/?$/ },
    { nombre: "linea", patron: /^\/linea\/([A-Za-z0-9]+)\/([^/]+)\/?$/ },
    { nombre: "bus", patron: /^\/bus\/([A-Za-z0-9]+)\/([^/]+)\/?$/ },
    { nombre: "paradas", patron: /^\/paradas\/?$/ },
    { nombre: "en-vivo", patron: /^\/en-vivo\/?$/ },
    { nombre: "mas", patron: /^\/mas\/?$/ },
    { nombre: "datos", patron: /^\/datos\/?$/ },
    { nombre: "planificar", patron: /^\/planificar\/?$/ },
    { nombre: "ruta", patron: /^\/planificar\/ruta\/(\d+)\/?$/ },
    { nombre: "favoritos", patron: /^\/favoritos\/?$/ },
    { nombre: "localidad", patron: /^\/localidad\/(.+?)\/?$/ },
    { nombre: "buzon", patron: /^\/buzon\/?$/ },
  ];

  function resolverRuta(ruta) {
    var camino = String(ruta || "/").split("?")[0].split("#")[0] || "/";
    for (var i = 0; i < RUTAS.length; i++) {
      var m = RUTAS[i].patron.exec(camino);
      if (m) {
        return { vista: RUTAS[i].nombre, params: m.slice(1), ruta: camino };
      }
    }
    return { vista: null, params: [], ruta: camino };
  }

  function navegar(ruta, reemplazar) {
    var resuelta = resolverRuta(ruta);
    if (!resuelta.vista) return false;
    // Navegación interna (un toque dentro de la app): se marca para
    // que «Volver» sepa que hay historial dentro de la app al que
    // regresar. El popstate (botón Atrás) no lleva la marca.
    resuelta.interno = !reemplazar;
    if (!reemplazar &&
        window.location.pathname + window.location.search === ruta) {
      // Ya estamos en esa ruta (p. ej. Volver al mapa desde un detalle):
      // volver a despachar la vista sin duplicar la entrada del historial.
      resuelta.interno = false;
      window.dispatchEvent(
        new CustomEvent("mapatpa:navegar", { detail: resuelta })
      );
      return true;
    }
    if (reemplazar) {
      window.history.replaceState({ vista: resuelta.vista }, "", ruta);
    } else {
      window.history.pushState({ vista: resuelta.vista }, "", ruta);
    }
    window.dispatchEvent(
      new CustomEvent("mapatpa:navegar", { detail: resuelta })
    );
    return true;
  }

  window.addEventListener("popstate", function (evento) {
    var resuelta = resolverRuta(window.location.pathname);
    window.dispatchEvent(
      new CustomEvent("mapatpa:navegar", { detail: resuelta })
    );
  });

  window.MapaTPARouter = {
    rutas: RUTAS.map(function (r) { return r.nombre; }),
    resolverRuta: resolverRuta,
    navegar: navegar,
  };
})();
