import datetime

GST_OFFSET = datetime.timedelta(hours=4)
VERSION_TAG = "v10.0"


def get_now_gst_str() -> str:
    now_gst = datetime.datetime.now(datetime.timezone.utc) + GST_OFFSET
    return now_gst.strftime("%Y-%m-%d %H:%M:%S GST")


def log_info(msg: str):
    print(f"[{get_now_gst_str()}] [{VERSION_TAG}] [INFO] {msg}", flush=True)


def log_success(msg: str):
    print(f"[{get_now_gst_str()}] [{VERSION_TAG}] [SUCCESS] {msg}", flush=True)


def log_warning(msg: str):
    print(f"[{get_now_gst_str()}] [{VERSION_TAG}] [WARNING] {msg}", flush=True)


def log_error(msg: str):
    print(f"[{get_now_gst_str()}] [{VERSION_TAG}] [ERROR] {msg}", flush=True)