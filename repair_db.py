# -*- coding: utf-8 -*-
"""
数据库抢救工具
==============
适用场景：打开系统或点击操作时出现下面这类提示：

    database disk image is malformed
    file is not a database
    数据库文件已损坏

它会在不动原文件的前提下，尽量把数据抢救出来：

  1. 体检 data/ledger.db 与自动备份；
  2. 把损坏数据库中还能读到的数据，抢救到一个全新的、结构完整的数据库
     （自动尝试：移开损坏的日志文件 → 修正被截断的文件头 → 逐表读数）；
  3. 列出可用的自动备份，让你挑选“抢救结果”或“某份备份”来接管；
  4. 替换前会把损坏的原文件改名留底，不删除任何东西。

使用前请先关闭正在运行的系统窗口（那一黑色窗口）。
双击同目录下的「修复数据库.bat」即可运行，也可执行：python repair_db.py
"""
import os
import sys
import shutil
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from backend import database as db  # noqa: E402

SHOW_TABLES = ["users", "settings", "ledger_years", "categories",
               "field_defs", "records", "operation_logs"]


def human(size):
    if size >= 1024 * 1024:
        return "%.1f MB" % (size / 1024.0 / 1024.0)
    return "%.1f KB" % (size / 1024.0)


def ask(prompt, default=""):
    try:
        return input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        return default


def main():
    print("=" * 62)
    print("                  数据库抢救工具")
    print("=" * 62)
    print("数据文件：" + db.DB_PATH)
    print("提示：运行本工具前，请先关闭正在运行的「启动系统.bat」窗口。")
    print()

    exists = os.path.exists(db.DB_PATH)
    healthy = True
    if exists:
        ok, msg = db.integrity_check(db.DB_PATH)
        healthy = ok
        print("[1/4] 检查数据文件")
        print("      文件大小    ：%s" % human(os.path.getsize(db.DB_PATH)))
        print("      完整性检查  ：%s" % ("通过" if ok else "未通过（%s）" % msg))
        extra = [p for p in db.db_files()[1:] if os.path.exists(p)]
        if extra:
            print("      附加日志文件：%s"
                  % "、".join("%s（%s）" % (os.path.basename(p),
                                          human(os.path.getsize(p))) for p in extra))
    else:
        print("[1/4] 检查数据文件")
        print("      文件不存在。若是全新安装，直接双击「启动系统.bat」会自动建库。")

    if exists and healthy and not extra:
        print("\n数据库检查通过，没有发现问题，无需修复。")
        print("如果仍无法登录，请改用「重置管理员账号.bat」。")
        return

    if exists and os.path.getsize(db.DB_PATH) == 0:
        print("\n数据库文件是 0 字节的空文件，里面没有可抢救的数据。")
        print("请直接双击「启动系统.bat」重新启动，系统会自动建一个干净的数据库。")
        return

    backups = db.list_backups()
    print("\n[2/4] 检查自动备份")
    if backups:
        for b in backups[:8]:
            print("      %s  %s  %s  %s"
                  % (b["mtime"], b["name"], human(b["size"]),
                     "完好" if b["ok"] else "已损坏"))
    else:
        print("      没有找到自动备份（data/backups 目录为空或不存在）。")

    if not exists:
        print("\n没有可抢救的数据文件，请直接重新启动系统。")
        return

    print("\n[3/4] 正在抢救，请稍候……")
    try:
        res = db.recover_db(keep_source=False)
    except Exception as ex:  # noqa: BLE001
        print("      抢救过程出错：%s" % ex)
        return

    if res.get("note"):
        print("      说明：" + res["note"])
    if res["stats"]:
        print("      %-16s %10s %10s" % ("表名", "读出", "写入"))
        for t in SHOW_TABLES:
            if t in res["stats"]:
                rd, wr = res["stats"][t]
                print("      %-16s %10d %10d" % (t, rd, wr))
    print("      合计：读出 %d 行，写入 %d 行" % (res["total_read"], res["total_written"]))
    if res["ok"]:
        print("      抢救结果：可用于恢复")
    else:
        print("      抢救结果：未通过完整性检查，不建议使用")
    for e in res["errors"][:5]:
        print("      · " + e)

    # 候选：抢救结果 + 最新一份完好备份
    cand = []
    if res.get("ok") and res.get("total_written", 0) > 0:
        cand.append(("抢救结果（本次自动处理）", res["dest"],
                     db.count_records(res["dest"])))
    for b in backups:
        if b["ok"]:
            cand.append(("%s 的自动备份" % b["mtime"], b["path"],
                         db.count_records(b["path"])))
            break

    print("\n[4/4] 请选择要用哪一份数据接管：")
    if not cand:
        print("      没有可用的数据来源（抢救结果不完整，也没有完好备份）。")
        print("      请找出以前的备份文件（浏览器下载目录里的「台账数据备份_*.db」、")
        print("      旧文件夹或 U 盘里的 data/ledger.db），再手动替换 data/ledger.db。")
        return
    for i, (label, path, cnt) in enumerate(cand, 1):
        print("      %d) %-28s 约 %d 条数据（%s）"
              % (i, label, cnt, human(os.path.getsize(path))))
    print("      0) 都不使用，退出（不改动任何文件）")

    ans = ask("      请输入序号 [1]: ", "1") or "1"
    if ans == "0":
        print("\n未做任何改动。")
        return
    try:
        label, path, cnt = cand[int(ans) - 1]
    except (ValueError, IndexError):
        print("\n输入无效，未做任何改动。")
        return

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    keep = db.DB_PATH + ".corrupt_%s" % stamp
    try:
        db.close_conn()
        if os.path.exists(db.DB_PATH):
            shutil.move(db.DB_PATH, keep)
        for suffix in ("-wal", "-shm", "-journal"):
            p = db.DB_PATH + suffix
            if os.path.exists(p):
                shutil.move(p, keep + suffix)
        shutil.copy2(path, db.DB_PATH)
    except OSError as ex:
        print("\n替换失败：%s" % ex)
        print("请确认系统窗口已关闭，且当前用户对该文件夹有写入权限。")
        return

    print("\n已用「%s」接管数据。" % label)
    print("  损坏的原文件已留底为：%s" % os.path.basename(keep))
    try:
        db.init_db()
        n_rec = len(db.query("SELECT id FROM records"))
        n_usr = len(db.query("SELECT id FROM users"))
        print("  接管后校验：台账记录 %d 条，用户 %d 个。" % (n_rec, n_usr))
    except Exception as ex:  # noqa: BLE001
        print("  接管后校验时出错：%s" % ex)
    print("\n完成。现在可以双击「启动系统.bat」启动系统。")


if __name__ == "__main__":
    try:
        main()
    except Exception as ex:  # noqa: BLE001
        print("\n处理失败：%s" % ex)
        print("请确认已关闭正在运行的系统窗口后重试。")
    finally:
        try:
            input("\n按回车键退出...")
        except EOFError:
            pass
