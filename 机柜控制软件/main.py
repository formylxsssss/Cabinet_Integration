import argparse


def main():
    import sys
    if sys.argv[1:] == ["--scope-worker"]:
        from instrument_control.scope_process import worker_main
        worker_main()
        return
    parser = argparse.ArgumentParser(description="TD 机柜控制")
    parser.add_argument("--check", action="store_true", help="输出环境检查报告，不打开界面")
    parser.add_argument("--scan", action="store_true", help="环境检查时枚举 USB，不发送仪器控制指令")
    parser.add_argument("--simulate", action="store_true", help="仅连接五台模拟设备，不扫描或连接实机")
    options = parser.parse_args()
    if options.check:
        from instrument_control.diagnostics import environment_text
        print(environment_text(options.scan))
        return
    from instrument_control.ui import main as open_ui
    open_ui(simulate=options.simulate)


if __name__ == "__main__":
    main()
