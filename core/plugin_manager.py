"""
core/plugin_manager.py — Gestor de complementos (plugins) de pyDCE.

Responsabilidades:
    - Validar e instalar paquetes .7z (manifest.json + .py + icono PNG).
    - Guardar los paquetes en core/plugins/ y su estado (habilitado / deshabilitado / error).
    - Cargar los modulos habilitados de forma aislada.
    - Aislar errores: cualquier excepcion de un plugin lo deshabilita sin cerrar el programa.
    - Modo a prueba de fallos: si la sesion anterior termino de forma abrupta (o se usa
      --safe-mode), el programa inicia con todos los plugins deshabilitados.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
import traceback

from PyQt6.QtCore import QObject, QTimer, pyqtSignal


TIPOS_VALIDOS = ("herramienta", "accion")
USOS_VALIDOS = ("grosor", "suavizado")
CAMPOS_OBLIGATORIOS = ("id", "version", "tipo", "entrada", "clase", "icono", "nombre")
TAMANO_MAXIMO_BYTES = 50 * 1024 * 1024
_RE_ID = re.compile(r"^[a-z0-9_]{1,64}$")


def elegir_traduccion(traducciones, codigo: str) -> str:
    """Elige el texto para el idioma activo con respaldo en: idioma base, en, es, primero disponible."""
    if isinstance(traducciones, str):
        return traducciones
    if not isinstance(traducciones, dict) or not traducciones:
        return ""
    if codigo in traducciones:
        return str(traducciones[codigo])
    base = codigo.split("-")[0].lower()
    for k, v in traducciones.items():
        if k.split("-")[0].lower() == base:
            return str(v)
    for k in ("en", "es"):
        if k in traducciones:
            return str(traducciones[k])
    return str(next(iter(traducciones.values())))


def _idioma_actual() -> str:
    from core.i18n import I18nManager
    return getattr(I18nManager(), 'codigo_idioma', 'es') or 'es'


class PluginInfo:
    """Datos de un plugin instalado (leidos de su manifest.json)."""

    def __init__(self, manifest: dict, ruta_7z: str, dir_extraido: str):
        self.manifest = manifest
        self.id = manifest["id"]
        self.version = str(manifest.get("version", ""))
        self.autor = str(manifest.get("autor", ""))
        self.tipo = manifest["tipo"]
        self.entrada = manifest["entrada"]
        self.clase = manifest["clase"]
        self.icono = manifest["icono"]
        self.usa = [u for u in manifest.get("usa", []) if u in USOS_VALIDOS]
        atajo = str(manifest.get("atajo", "") or "").strip().upper()
        self.atajo = atajo if (len(atajo) == 1 and "A" <= atajo <= "Z") else ""
        self.nombre = manifest.get("nombre", {})
        self.descripcion = manifest.get("descripcion", {})
        self.ruta_7z = ruta_7z
        self.dir_extraido = dir_extraido
        self.ruta_icono = os.path.join(dir_extraido, self.icono) if dir_extraido else ""
        self.habilitado = False
        self.error = ""

    def nombre_local(self) -> str:
        return elegir_traduccion(self.nombre, _idioma_actual()) or self.id

    def descripcion_local(self) -> str:
        return elegir_traduccion(self.descripcion, _idioma_actual())


class PluginError(Exception):
    pass


# --------------------------------------------------------------------------- 7z
def _rutas_seguras(nombres) -> bool:
    for n in nombres:
        norm = n.replace("\\", "/")
        if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm):
            return False
        if ".." in norm.split("/"):
            return False
    return True


def _extraer_7z(ruta_7z: str, destino: str):
    """Extrae un .7z validando rutas y tamano total. Devuelve la carpeta base (donde esta manifest.json)."""
    try:
        import py7zr
    except ImportError as e:
        raise PluginError("py7zr") from e

    try:
        with py7zr.SevenZipFile(ruta_7z, mode="r") as z:
            if z.needs_password():
                raise PluginError("password")
            infos = z.list()
            nombres = [i.filename for i in infos]
            if not _rutas_seguras(nombres):
                raise PluginError("rutas")
            total = sum(int(getattr(i, "uncompressed", 0) or 0) for i in infos)
            if total > TAMANO_MAXIMO_BYTES:
                raise PluginError("tamano")
            z.extractall(path=destino)
    except PluginError:
        raise
    except Exception as e:
        raise PluginError(f"7z: {e}") from e

    if os.path.isfile(os.path.join(destino, "manifest.json")):
        return destino
    # Admitir paquetes comprimidos con una carpeta raiz unica
    entradas = [e for e in os.listdir(destino) if not e.startswith(".")]
    if len(entradas) == 1:
        sub = os.path.join(destino, entradas[0])
        if os.path.isdir(sub) and os.path.isfile(os.path.join(sub, "manifest.json")):
            return sub
    raise PluginError("manifest")


def _leer_y_validar_manifest(base: str) -> dict:
    try:
        with open(os.path.join(base, "manifest.json"), "r", encoding="utf-8") as f:
            manifest = json.load(f)
    except Exception as e:
        raise PluginError(f"manifest: {e}") from e

    if not isinstance(manifest, dict):
        raise PluginError("manifest")
    faltan = [c for c in CAMPOS_OBLIGATORIOS if c not in manifest]
    if faltan:
        raise PluginError("campos: " + ", ".join(faltan))
    if not _RE_ID.match(str(manifest["id"])):
        raise PluginError("id")
    if manifest["tipo"] not in TIPOS_VALIDOS:
        raise PluginError("tipo")
    for clave in ("entrada", "icono"):
        rel = str(manifest[clave])
        if not _rutas_seguras([rel]) or not os.path.isfile(os.path.join(base, rel)):
            raise PluginError(f"archivo: {rel}")
    if not str(manifest["entrada"]).endswith(".py"):
        raise PluginError("entrada")
    if not isinstance(manifest["nombre"], (dict, str)):
        raise PluginError("nombre")
    return manifest


# ---------------------------------------------------------------------- gestor
class PluginManager(QObject):
    """Gestor unico de plugins (singleton)."""

    plugins_cambiados = pyqtSignal()

    _instancia = None

    @classmethod
    def instancia(cls) -> "PluginManager":
        if cls._instancia is None:
            cls._instancia = PluginManager()
        return cls._instancia

    def __init__(self):
        super().__init__()
        self.main_window = None
        self.dir_plugins = self._resolver_dir_plugins()
        self.dir_cache = os.path.join(self.dir_plugins, "_cache")
        self.ruta_estado = os.path.join(self.dir_plugins, "plugins.json")
        self.ruta_lock = os.path.join(self.dir_plugins, ".session_lock")
        self.plugins: dict[str, PluginInfo] = {}
        self.cargados: dict[str, object] = {}   # id -> PluginToolAdapter | PluginAction
        self.modo_seguro = ""                   # "", "fallo" o "manual"
        self._errores_en_curso = set()
        self._hook_anterior = None

    # ----------------------------------------------------------------- rutas
    @staticmethod
    def _resolver_dir_plugins() -> str:
        base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "plugins")
        try:
            os.makedirs(base, exist_ok=True)
            prueba = os.path.join(base, ".write_test")
            with open(prueba, "w") as f:
                f.write("ok")
            os.remove(prueba)
            return base
        except OSError:
            # Instalacion de solo lectura (p. ej. Program Files): usar carpeta del usuario
            alt = os.path.join(os.path.expanduser("~"), ".pydce", "plugins")
            os.makedirs(alt, exist_ok=True)
            return alt

    # ---------------------------------------------------------------- estado
    def _leer_estado(self) -> dict:
        try:
            with open(self.ruta_estado, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
        return {"habilitados": [], "errores": {}}

    def _guardar_estado(self):
        data = {
            "habilitados": [pid for pid, p in self.plugins.items() if p.habilitado],
            "errores": {pid: p.error for pid, p in self.plugins.items() if p.error},
        }
        try:
            with open(self.ruta_estado, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError as e:
            print(f"[plugins] No se pudo guardar el estado: {e}")

    # --------------------------------------------------------------- inicio
    def iniciar(self, main_window, forzar_modo_seguro: bool = False):
        """Escanea core/plugins, aplica el modo seguro si corresponde y carga los habilitados."""
        self.main_window = main_window
        self.escanear()
        estado = self._leer_estado()
        habilitados = [pid for pid in estado.get("habilitados", []) if pid in self.plugins]
        for pid, msg in estado.get("errores", {}).items():
            if pid in self.plugins:
                self.plugins[pid].error = str(msg)

        if os.path.exists(self.ruta_lock) and habilitados:
            self.modo_seguro = "fallo"
        elif forzar_modo_seguro and habilitados:
            self.modo_seguro = "manual"

        if self.modo_seguro:
            habilitados = []
            for p in self.plugins.values():
                p.habilitado = False
            self._guardar_estado()

        for pid in habilitados:
            self.plugins[pid].habilitado = True
            self._cargar(self.plugins[pid])
        self._guardar_estado()
        self._actualizar_lock()
        self._instalar_excepthook()

    def cerrar_sesion(self):
        """Cierre normal: elimina el marcador de sesion."""
        try:
            if os.path.exists(self.ruta_lock):
                os.remove(self.ruta_lock)
        except OSError:
            pass

    def _actualizar_lock(self):
        try:
            if self.cargados:
                with open(self.ruta_lock, "w", encoding="utf-8") as f:
                    json.dump(sorted(self.cargados.keys()), f)
            elif os.path.exists(self.ruta_lock):
                os.remove(self.ruta_lock)
        except OSError:
            pass

    # ------------------------------------------------------------- escaneo
    def escanear(self):
        anteriores = {pid: (p.habilitado, p.error) for pid, p in self.plugins.items()}
        self.plugins = {}
        for nombre in sorted(os.listdir(self.dir_plugins)):
            if not nombre.lower().endswith(".7z"):
                continue
            ruta = os.path.join(self.dir_plugins, nombre)
            try:
                info = self._preparar_info(ruta)
            except PluginError as e:
                print(f"[plugins] Paquete invalido {nombre}: {e}")
                continue
            if info.id in anteriores:
                info.habilitado, info.error = anteriores[info.id]
            self.plugins[info.id] = info

    def _preparar_info(self, ruta_7z: str) -> PluginInfo:
        """Extrae (o reutiliza la cache) del paquete y devuelve su PluginInfo."""
        stat = os.stat(ruta_7z)
        sello = f"{stat.st_size}-{int(stat.st_mtime)}"
        clave = os.path.splitext(os.path.basename(ruta_7z))[0]
        destino = os.path.join(self.dir_cache, clave)
        ruta_sello = os.path.join(destino, ".sello")
        base = None
        if os.path.isfile(ruta_sello):
            try:
                with open(ruta_sello, "r") as f:
                    guardado = f.read().split("\n")
                if guardado[0] == sello and len(guardado) > 1 and os.path.isdir(guardado[1]):
                    base = guardado[1]
            except OSError:
                base = None
        if base is None:
            shutil.rmtree(destino, ignore_errors=True)
            os.makedirs(destino, exist_ok=True)
            try:
                base = _extraer_7z(ruta_7z, destino)
            except PluginError:
                shutil.rmtree(destino, ignore_errors=True)
                raise
            with open(ruta_sello, "w") as f:
                f.write(f"{sello}\n{base}")
        manifest = _leer_y_validar_manifest(base)
        return PluginInfo(manifest, ruta_7z, base)

    # --------------------------------------------------------- instalacion
    def validar_paquete(self, ruta_7z: str) -> PluginInfo:
        """Valida un .7z externo sin instalarlo. Lanza PluginError si es invalido."""
        tmp = tempfile.mkdtemp(prefix="pydce_plugin_")
        try:
            base = _extraer_7z(ruta_7z, tmp)
            manifest = _leer_y_validar_manifest(base)
            return PluginInfo(manifest, ruta_7z, "")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def instalar(self, ruta_7z: str) -> PluginInfo:
        """Copia el paquete a core/plugins/<id>.7z (deshabilitado). Reemplaza versiones previas."""
        info = self.validar_paquete(ruta_7z)
        if info.id in self.plugins:
            self.eliminar(info.id, emitir=False)
        destino = os.path.join(self.dir_plugins, f"{info.id}.7z")
        shutil.copy2(ruta_7z, destino)
        nuevo = self._preparar_info(destino)
        self.plugins[nuevo.id] = nuevo
        self._guardar_estado()
        self.plugins_cambiados.emit()
        return nuevo

    def eliminar(self, pid: str, emitir: bool = True):
        info = self.plugins.get(pid)
        if not info:
            return
        self._descargar(pid)
        try:
            if os.path.exists(info.ruta_7z):
                os.remove(info.ruta_7z)
        except OSError as e:
            print(f"[plugins] No se pudo eliminar {info.ruta_7z}: {e}")
        clave = os.path.splitext(os.path.basename(info.ruta_7z))[0]
        shutil.rmtree(os.path.join(self.dir_cache, clave), ignore_errors=True)
        del self.plugins[pid]
        self._guardar_estado()
        self._actualizar_lock()
        if emitir:
            self.plugins_cambiados.emit()

    def establecer_habilitados(self, ids_habilitados):
        """Aplica el estado elegido en el administrador (carga / descarga sin reiniciar)."""
        ids = set(ids_habilitados)
        for pid, info in self.plugins.items():
            if pid in ids and not info.habilitado:
                info.habilitado = True
                info.error = ""
                self._cargar(info)
            elif pid not in ids and info.habilitado:
                info.habilitado = False
                self._descargar(pid)
        self._guardar_estado()
        self._actualizar_lock()
        self.plugins_cambiados.emit()

    # --------------------------------------------------------------- carga
    def _nombre_modulo(self, pid: str) -> str:
        return f"pydce_plugin_{pid}"

    def _cargar(self, info: PluginInfo) -> bool:
        from core.plugin_api import PluginTool, PluginAction, PluginToolAdapter
        nombre_mod = self._nombre_modulo(info.id)
        ruta_py = os.path.join(info.dir_extraido, info.entrada)
        sys.modules.pop(nombre_mod, None)
        sys.path.insert(0, info.dir_extraido)
        try:
            spec = importlib.util.spec_from_file_location(nombre_mod, ruta_py)
            if spec is None or spec.loader is None:
                raise PluginError("spec")
            modulo = importlib.util.module_from_spec(spec)
            sys.modules[nombre_mod] = modulo
            spec.loader.exec_module(modulo)
            clase = getattr(modulo, info.clase, None)
            if clase is None:
                raise PluginError(f"clase: {info.clase}")
            if info.tipo == "herramienta":
                if not issubclass(clase, PluginTool):
                    raise PluginError("PluginTool")
                self.cargados[info.id] = PluginToolAdapter(info, clase(), self)
            else:
                if not issubclass(clase, PluginAction):
                    raise PluginError("PluginAction")
                self.cargados[info.id] = clase()
            return True
        except Exception as e:
            sys.modules.pop(nombre_mod, None)
            info.habilitado = False
            info.error = self._resumen_error(e)
            print(f"[plugins] Error al cargar {info.id}:\n{traceback.format_exc()}")
            return False
        finally:
            try:
                sys.path.remove(info.dir_extraido)
            except ValueError:
                pass

    def _descargar(self, pid: str):
        obj = self.cargados.pop(pid, None)
        if obj is not None and hasattr(obj, 'cerrar_ventanas'):
            obj.cerrar_ventanas()
        if obj is not None and self._herramienta_activa() is obj:
            self.volver_a_herramienta_programa()
        sys.modules.pop(self._nombre_modulo(pid), None)

    # ----------------------------------------------------- aislamiento de errores
    @staticmethod
    def _resumen_error(exc) -> str:
        return f"{type(exc).__name__}: {exc}"[:300]

    def llamar_seguro(self, info: PluginInfo, fn, *args, defecto=None):
        """Ejecuta codigo del plugin; ante cualquier excepcion lo deshabilita sin cerrar el programa."""
        if info.id not in self.cargados:
            return defecto
        try:
            return fn(*args)
        except Exception as e:
            print(f"[plugins] Error en {info.id}:\n{traceback.format_exc()}")
            self.reportar_error(info.id, self._resumen_error(e))
            return defecto

    def reportar_error(self, pid: str, mensaje: str):
        if pid in self._errores_en_curso:
            return
        info = self.plugins.get(pid)
        if info is None:
            return
        self._errores_en_curso.add(pid)
        info.habilitado = False
        info.error = mensaje
        self._guardar_estado()
        # Diferir: el error puede ocurrir dentro de paintEvent o de un evento de mouse
        QTimer.singleShot(0, lambda: self._finalizar_error(pid, mensaje))

    def _finalizar_error(self, pid: str, mensaje: str):
        self._descargar(pid)
        self._actualizar_lock()
        self.plugins_cambiados.emit()
        info = self.plugins.get(pid)
        nombre = info.nombre_local() if info else pid
        try:
            from PyQt6.QtWidgets import QMessageBox
            from core.i18n import t
            QMessageBox.warning(
                self.main_window, t("Plugins"),
                t("El plugin \"{nombre}\" produjo un error y fue deshabilitado.").format(nombre=nombre)
                + "\n\n" + mensaje
            )
        finally:
            self._errores_en_curso.discard(pid)

    def _id_desde_traceback(self, tb):
        cache = os.path.normcase(os.path.abspath(self.dir_cache))
        for frame, _ in traceback.walk_tb(tb):
            ruta = os.path.normcase(os.path.abspath(frame.f_code.co_filename))
            if ruta.startswith(cache + os.sep):
                for pid, info in self.plugins.items():
                    if info.dir_extraido and ruta.startswith(os.path.normcase(os.path.abspath(info.dir_extraido)) + os.sep):
                        return pid
        return None

    def _instalar_excepthook(self):
        """Captura excepciones no manejadas originadas en plugins (p. ej. en slots de Qt propios del plugin)."""
        if self._hook_anterior is not None:
            return
        self._hook_anterior = sys.excepthook

        def _hook(exc_type, exc, tb):
            pid = self._id_desde_traceback(tb) if tb is not None else None
            if pid:
                traceback.print_exception(exc_type, exc, tb)
                self.reportar_error(pid, self._resumen_error(exc))
                return
            anterior = self._hook_anterior
            if anterior is not None and anterior is not sys.__excepthook__:
                anterior(exc_type, exc, tb)
                return
            # Mismo comportamiento que PyQt6 sin hook propio: dentro del bucle de eventos, imprimir y abortar
            sys.__excepthook__(exc_type, exc, tb)
            from PyQt6.QtCore import QThread, qFatal
            hilo = QThread.currentThread()
            if hilo is not None and hilo.loopLevel() > 0:
                qFatal("Unhandled Python exception")

        sys.excepthook = _hook

    # ------------------------------------------------------------ uso
    def _canvas(self):
        mw = self.main_window
        return getattr(mw, 'lienzo', None) if mw is not None else None

    def _herramienta_activa(self):
        c = self._canvas()
        return getattr(c, 'active_tool_obj', None) if c is not None else None

    def plugin_activo_id(self) -> str | None:
        tool = self._herramienta_activa()
        return getattr(tool, 'plugin_id', None)

    def plugins_habilitados(self):
        """Plugins cargados correctamente, en orden alfabetico segun el idioma activo."""
        lista = [self.plugins[pid] for pid in self.cargados if pid in self.plugins]
        return sorted(lista, key=lambda p: p.nombre_local().lower())

    def activar(self, pid: str):
        obj = self.cargados.get(pid)
        info = self.plugins.get(pid)
        if obj is None or info is None or self._canvas() is None:
            return
        if info.tipo == "herramienta":
            panel = getattr(self.main_window, 'tool_panel', None)
            if panel is not None and hasattr(panel, 'activar_herramienta_externa'):
                panel.activar_herramienta_externa(obj)
            else:
                self._canvas().set_active_tool(obj)
            self.plugins_cambiados.emit()
        else:
            from core.plugin_api import PluginAPI
            canvas = self._canvas()
            api = PluginAPI(canvas, self.main_window, info)
            self.llamar_seguro(info, obj.ejecutar, api)

    def volver_a_herramienta_programa(self):
        c = self._canvas()
        if c is not None:
            c.drawing = False
        panel = getattr(self.main_window, 'tool_panel', None) if self.main_window else None
        if panel is None:
            return
        tool = getattr(panel, 'ultima_herramienta_programa', None)
        if tool is None:
            from tools.pencil import PencilTool
            for btn in panel.button_group.buttons():
                if isinstance(btn.property("tool_obj"), PencilTool):
                    tool = btn.property("tool_obj")
                    break
        if tool is not None:
            panel.select_tool(tool)
        self.plugins_cambiados.emit()

    # ------------------------------------------------------------- atajos
    @staticmethod
    def _letras_programa() -> set:
        from gui.dialogo_atajos import DEFAULT_SHORTCUTS, cargar_atajos
        letras = {str(v).upper() for v in DEFAULT_SHORTCUTS.values() if v}
        letras |= {str(v).upper() for v in cargar_atajos().values() if v}
        return letras

    def atajo_en_conflicto(self, info: PluginInfo) -> bool:
        return bool(info.atajo) and info.atajo in self._letras_programa()

    def atajos_activos(self) -> dict:
        """{letra: id} de plugins habilitados sin conflicto con el programa ni entre si."""
        ocupadas = self._letras_programa()
        resultado = {}
        for info in self.plugins_habilitados():
            if info.atajo and info.atajo not in ocupadas and info.atajo not in resultado:
                resultado[info.atajo] = info.id
        return resultado
