# -*- coding: utf-8 -*-
"""
管理员账号应急重置工具
======================
适用场景：管理员被误停用、忘记管理员密码，或升级替换后管理员无法登录。

作用：
  1. 找到数据库中的管理员账号（role=admin），将其启用（enabled=1）；
  2. 如果一个管理员都不存在，则自动重建 admin；
  3. 可选：把该管理员密码重置为 admin123。

运行前请先关闭正在运行的系统窗口。双击同目录下的
「重置管理员账号.bat」即可，也可用命令：python reset_admin.py
数据（台账、设置等）不会被改动，本工具只处理管理员账号本身。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from backend import database as db  # noqa: E402


def main():
    # 先体检：数据库若已损坏，先把情况说清楚，别让用户误以为是账号问题
    status, note = db.ensure_healthy()
    if status == "corrupt":
        print("数据库文件已损坏，暂时无法处理管理员账号：")
        print("  " + note)
        print("请先双击目录下的「修复数据库.bat」抢救数据，再运行本工具。")
        return
    if status == "recovered":
        print("检测到数据库文件损坏，已自动抢救并接管：")
        print("  " + note)
    db.init_db()  # init_db 自带「至少一个启用管理员」的自愈逻辑
    rows = db.query("SELECT id,username,real_name,enabled FROM users "
                    "WHERE role='admin' ORDER BY id")
    if not rows:
        print("未找到管理员账号，已由系统自动重建 admin / admin123。")
        db.init_db()
        rows = db.query("SELECT id,username,real_name,enabled FROM users "
                        "WHERE role='admin' ORDER BY id")

    print("当前管理员账号：")
    for r in rows:
        status = "启用" if r["enabled"] else "已停用"
        print("  - id=%s  用户名=%s  姓名=%s  状态=%s"
              % (r["id"], r["username"], r["real_name"] or "", status))

    # 确保至少第一个管理员处于启用状态
    first = rows[0]
    if not first["enabled"]:
        db.execute("UPDATE users SET enabled=1 WHERE id=?", (first["id"],))
        print("已将管理员「%s」恢复为启用状态。" % first["username"])

    ans = input("\n是否同时把管理员「%s」的密码重置为 admin123？(y/N): "
                % first["username"]).strip().lower()
    if ans in ("y", "yes", "是"):
        db.execute("UPDATE users SET password=? WHERE id=?",
                   (db.hash_password("admin123"), first["id"]))
        print("密码已重置为 admin123，请登录后立即在「系统设置」中修改。")
    else:
        print("未改动密码。")

    print("\n完成。现在可以重新双击「启动系统.bat」，用管理员账号登录。")


if __name__ == "__main__":
    try:
        main()
    except Exception as ex:  # noqa: BLE001
        print("处理失败：%s" % ex)
        low = str(ex).lower()
        if "malformed" in low or "not a database" in low:
            print("数据库文件已损坏，请先双击「修复数据库.bat」抢救数据。")
        else:
            print("请确认已关闭正在运行的系统窗口后重试。")
    finally:
        try:
            input("\n按回车键退出...")
        except EOFError:
            pass
