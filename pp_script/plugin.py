import typing
from uuid import uuid4

from pp_script.core import (
    _logger,
    EventType,
    Event,
    Rect,
    get_window_info,
    get_monitor_rect,
    get_time,
    PPVar,
)
from pp_script.detection.computer_vision import (
    ComputerVision,
    cv_in_range,
    cv_to_hsv,
    cv_to_gray,
)
from pp_script.detection.mem_reader import ProcessMemoryReader
from pp_script.detection.http import HTTPHandler


class Plugin:
    METADATA: dict = {
        "name": None,
        "version": None,
        "author": None,
    }
    PATH: str = None  # type: ignore
    DEBUG_FOLDER: str = None  # type: ignore

    @classmethod
    def ID(cls):
        data = cls.METADATA
        full_id = f"{data.get("name", "NAME")}"
        full_id += f" v{data.get("version", "VERSION")}"
        full_id += f" by {data.get("author", "AUTHOR")}"
        return full_id

    def __init__(self):
        self._event_types: dict[str, EventType] = {}
        super().__init__()
        self._lib_version = self.METADATA.get("req_lib_ver", 9999)
        self._logger = _logger.getChild(self.METADATA.get("name", "plugin"))

        self.rect: Rect = None  # type: ignore
        self.focused: bool = None  # type: ignore
        self._target_window_regex = None
        self._force_focus = False
        self._target_monitor = 1
        self._last_focus_and_rect_update = 0
        self._last_focus_and_rect_message = None

        self._cv: ComputerVision = None  # type: ignore
        self._pmr: ProcessMemoryReader = None  # type: ignore
        self._http_handler: HTTPHandler = None  # type: ignore

        self.events: dict[typing.Any, Event] = {}

    def get_importable_attributes(self):
        attr = {
            "init": self._set_plugin_data,
            "raise_event": self._raise_event,
            "log_debug": self._logger.debug,
            "get_time": get_time,
            "plugin_is_focused": self._is_focused,
            "PPVar": PPVar,
            # CV
            "capture": self.capture,
            "match_template": self.match_template,
            "get_region_fill_ratio": self.get_region_fill_ratio,
            "cv_in_range": cv_in_range,
            "cv_to_hsv": cv_to_hsv,
            "cv_to_gray": cv_to_gray,
            # Process Memory Reading
            "read_pointer": self.read_pointer,
        }
        if self._lib_version <= 2:
            attr["http_get"] = self._http_get_v2
        else:
            attr["http_get"] = self.http_get

        return attr

    def _set_plugin_data(self, data: dict):
        self._target_window_regex = data.get("target_window")

        events: dict = data.get("events", {})
        for type_key, values in events.items():
            assert isinstance(type_key, str), "Event type keys should be strings"
            assert isinstance(values, dict), "Event type values should be dictionaries"
            values.setdefault("name", type_key)
            self._event_types[type_key] = EventType(values)

        if (cv_values := data.get("cv")) is not None:
            self._cv = ComputerVision(
                cv_values,
                self.PATH,
                self.DEBUG_FOLDER,
                self._lib_version,
            )

        if (pmr_values := data.get("pmr")) is not None:
            self._pmr = ProcessMemoryReader(pmr_values, self._logger)

        if (http_values := data.get("http")) is not None:
            self._http_handler = HTTPHandler(
                http_values,
                self._logger,
                self._lib_version,
            )

        self._update_internals()

    def _is_focused(self) -> bool:
        return self.focused

    def update(self):
        if self._http_handler:
            self._http_handler.thread_lock.acquire()
        self.events = {}
        self._update_internals()

    def post_update(self):
        if self._http_handler:
            self._http_handler.thread_lock.release()

    def _update_internals(self):
        now = get_time()
        if now - self._last_focus_and_rect_update > 1.0:
            self._last_focus_and_rect_update = now
            self.rect, self.focused, msg = self._update_focus_and_rect()  # type: ignore
            if msg != self._last_focus_and_rect_message:
                if self.focused:
                    self._logger.info(msg=msg)
                else:
                    self._logger.warning(msg=msg)
                self._last_focus_and_rect_message = msg

        if self._cv:
            self._cv.update(self.rect, self.focused)
        if self._pmr:
            self._pmr.update()

    def _update_focus_and_rect(self):
        if self._target_window_regex is not None:
            rect, focused, title = get_window_info(self._target_window_regex)
            if title is None:
                message = f"Target window '{self._target_window_regex}' not found, targeting monitor {self._target_monitor} instead"
                rect = get_monitor_rect(self._target_monitor)
            else:
                message = f"Targeting window '{title}'"

            if self._force_focus:
                focused = True
                message += f", force focused"
            else:
                message += ", focused" if focused else ", unfocused"
        else:
            message = f"Targeting monitor {self._target_monitor}, focused (always)"
            rect = get_monitor_rect(self._target_monitor)
            focused = True

        message += f"\nRect = {rect}"
        return rect, focused, message

    def _raise_event(self, values: dict):
        event_id = values.pop("id", uuid4().hex)
        if event_id is not str:
            event_id = str(event_id)
        if event_id in self.events:
            self._logger.warning(
                f"Raising an event with ID={event_id}, an event with that ID was already raised this update and will be overwritten"
            )
        type_name = values.pop("type", None)
        event_type = None
        if type_name is not None:
            event_type = self._event_types[type_name]
        event = Event(event_type, values)
        self.events[event_id] = event

    def terminate(self):
        if self._http_handler:
            self._http_handler.terminate()

    # CV attributes
    @property
    def cv(self):
        if not self._cv:
            raise Exception("Internal CV object was not initialized.")
        return self._cv

    def capture(
        self,
        regions: tuple[str] = (),  # type: ignore
        file: str = None,  # type: ignore
        debug=False,
    ) -> bool:
        return self.cv.capture(regions=regions, file=file, debug=debug)

    def match_template(
        self,
        template: str,
        region: str,
        filter=None,
        div: tuple = (0, 1, 0, 1),
        debug: bool = False,
    ) -> dict:
        return self.cv.match_template(
            template_name=template,
            region_name=region,
            filter=filter,
            div=div,
            debug=debug,
        )

    def get_region_fill_ratio(
        self,
        region: str,
        filter=None,
        div: tuple = (0, 1, 0, 1),
        debug: bool = False,
    ) -> float:
        return self.cv.get_region_fill_ratio(
            region_name=region,
            filter=filter,
            div=div,
            debug=debug,
        )

    # PMR attributes
    @property
    def pmr(self):
        if not self._pmr:
            raise Exception("Internal PMR object was not initialized.")
        return self._pmr

    def read_pointer(self, pointer_name: str, debug=False):
        return self.pmr.read_pointer(pointer_name=pointer_name, debug=debug)

    # HTTP attributes
    @property
    def http_handler(self):
        if not self._http_handler:
            raise Exception("Internal HTTP object was not initialized.")
        return self._http_handler

    def http_get(self, url: str, timeout=0.1) -> dict:
        return self.http_handler.get(url=url, timeout=timeout)

    def _http_get_v2(self, path_name: str) -> dict:
        return self.http_handler._get_v2(path_name=path_name)
