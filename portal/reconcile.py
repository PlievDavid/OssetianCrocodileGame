"""Offline reconciliation only. Never issues HTTP requests or invents portal evidence."""

import argparse
from contextlib import closing
from pathlib import Path
import sqlite3


def main(argv=None):
    cmd = argparse.ArgumentParser(description="Сверка неподтверждённых начислений при остановленной игре.")
    cmd.add_argument("database", type=Path, help="Существующий файл SQLite")
    cmd.add_argument("--match")
    cmd.add_argument("--player")
    cmd.add_argument("--round", type=int)
    cmd.add_argument("--mission", type=int)
    cmd.add_argument("--verified-outcome", choices=("credited", "not-credited"),
                     help="Только после независимой проверки у портала. Без этого флага: только просмотр.")
    args = cmd.parse_args(argv)
    key = args.match, args.player, args.round, args.mission
    if args.verified_outcome and any(k is None for k in key):
        cmd.error("Укажите match, player, round и mission для одной сверенной операции.")
    mode = "rw" if args.verified_outcome else "ro"
    uri = args.database.resolve().as_uri() + "?mode=" + mode
    with closing(sqlite3.connect(uri, uri=True)) as db:
        if not args.verified_outcome:
            for row in db.execute("""SELECT match_id, player_id, round, mission, points, delta
                                  FROM portal_points WHERE state='unconfirmed'
                                  ORDER BY match_id, player_id, round"""):
                print("match=%s player=%s round=%s mission=%s points=%s delta=%s" % row)
            return 0
        with db:
            changed = db.execute("""UPDATE portal_points SET state=? WHERE match_id=? AND player_id=?
                                 AND round=? AND mission=? AND state='unconfirmed'""",
                                 ("saved" if args.verified_outcome == "credited" else "pending", *key)).rowcount
        if changed != 1:
            print("Нет подходящей неподтверждённой операции; ничего не изменено.")
            return 1
        print("Локальная запись сверена. Запрос порталу не отправлялся.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
