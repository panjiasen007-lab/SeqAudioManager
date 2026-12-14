"""界面多语言（i18n）基础设施。

覆盖范围与取舍
--------------
一个桌面工具全部字符串 × 8 语言是数千条的翻译量，一次性做完既不现实也不负责
（机翻的质量反而伤体验）。所以这里采取**渐进式**：

1. 基础设施先建好：``tr()`` 按键取值、``set_locale()`` 运行时切换、
   语言菜单挂在「更多」里，切完立即刷新；
2. **首屏最常看到的字符串**（工具栏按钮、统计卡、主菜单、状态栏、判定结论、
   主题名、语言名）先翻译 8 语言；
3. 设置面板、对话框等深层的字段文案暂以中文为准，后续按优先级补齐。

翻译语言：简体中文、繁体中文、英文、日文、韩文、俄文、法文、德文。
"""

from __future__ import annotations

import re

#: 语言代码 -> 显示名（用各自语言书写，方便切换时辨认）
LOCALE_NAMES = {
    "zh_CN": "简体中文",
    "zh_TW": "繁體中文",
    "en": "English",
    "ja": "日本語",
    "ko": "한국어",
    "ru": "Русский",
    "fr": "Français",
    "de": "Deutsch",
}

_current = "zh_CN"

# ---------------------------------------------------------------- 词条表

# 键 -> 各语言译文。缺某个语言时回退到简体中文，保证任何语言下都不出现空白。
_TRANSLATIONS: dict[str, dict[str, str]] = {
    # 工具栏
    # 八列功能区的小标题。它们只有 2~4 个字，是用户扫视功能的锚点 ——
    # 比按钮文字更早被读到，所以要选最"口语"的分类词，不要用"操作"/"工具"这种空词。
    "action_col_import": {"zh_CN": "导入", "zh_TW": "匯入", "en": "Import", "ja": "読み込み",
                          "ko": "가져오기", "ru": "Импорт", "fr": "Importer", "de": "Import"},
    # 沿用「导入」的词根：这两列都是对"列表本身"动手，不碰磁盘文件
    "action_col_list": {"zh_CN": "列表", "zh_TW": "清單", "en": "List", "ja": "リスト",
                        "ko": "목록", "ru": "Список", "fr": "Liste", "de": "Liste"},
    # 播放列表单独成列：它是"长期资产"（可反复载入），与一次性增删不同类
    "action_col_playlist": {"zh_CN": "歌单", "zh_TW": "歌單", "en": "Playlist", "ja": "プレイリスト",
                            "ko": "재생목록", "ru": "Плейлист", "fr": "Playlist", "de": "Playlist"},
    "action_col_process": {"zh_CN": "处理", "zh_TW": "處理", "en": "Process", "ja": "処理",
                           "ko": "처리", "ru": "Обработка", "fr": "Traitement", "de": "Verarbeiten"},
    "action_col_write": {"zh_CN": "写入", "zh_TW": "寫入", "en": "Write", "ja": "書き込み",
                         "ko": "쓰기", "ru": "Запись", "fr": "Écriture", "de": "Schreiben"},
    "action_col_check": {"zh_CN": "检查", "zh_TW": "檢查", "en": "Inspect", "ja": "検査",
                         "ko": "검사", "ru": "Проверка", "fr": "Inspection", "de": "Prüfen"},
    # 危险操作独占一列：标题用「清理」而不是「危险」—— 用户扫视时看到的是动作，
    # 不是风险等级；风险由按钮的 danger 描边和二次确认承担。
    "action_col_danger": {"zh_CN": "清理", "zh_TW": "清理", "en": "Cleanup", "ja": "クリーン",
                          "ko": "정리", "ru": "Очистка", "fr": "Nettoyage", "de": "Bereinigen"},
    "action_col_view": {"zh_CN": "视图", "zh_TW": "檢視", "en": "View", "ja": "表示",
                        "ko": "보기", "ru": "Вид", "fr": "Affichage", "de": "Ansicht"},
    # 「删除选中」原先直接把中文当 key 传进 _button()，而词条表里没有它 ——
    # 结果 8 种语言的界面上都印着中文「删除选中」。补词条即可，不必改调用点。
    "delete_selected": {"zh_CN": "删除选中", "zh_TW": "刪除選取", "en": "Delete Selected",
                        "ja": "選択を削除", "ko": "선택 삭제", "ru": "Удалить выбранное",
                        "fr": "Supprimer la sélection", "de": "Auswahl löschen"},
    "add_files": {"zh_CN": "添加文件", "zh_TW": "加入檔案", "en": "Add Files", "ja": "ファイル追加",
                  "ko": "파일 추가", "ru": "Добавить файлы", "fr": "Ajouter des fichiers", "de": "Dateien hinzufügen"},
    "add_folder": {"zh_CN": "添加文件夹", "zh_TW": "加入資料夾", "en": "Add Folder", "ja": "フォルダー追加",
                   "ko": "폴더 추가", "ru": "Добавить папку", "fr": "Ajouter un dossier", "de": "Ordner hinzufügen"},
    "remove": {"zh_CN": "移除", "zh_TW": "移除", "en": "Remove", "ja": "削除", "ko": "제거",
               "ru": "Удалить", "fr": "Retirer", "de": "Entfernen"},
    "clear": {"zh_CN": "清空列表", "zh_TW": "清空列表", "en": "Clear List", "ja": "リストを消去",
              "ko": "목록 비우기", "ru": "Очистить список", "fr": "Vider la liste", "de": "Liste leeren"},
    "auto": {"zh_CN": "一键全自动", "zh_TW": "一鍵全自動", "en": "Auto Process", "ja": "一括自動処理",
             "ko": "자동 처리", "ru": "Автообработка", "fr": "Tout automatiser", "de": "Automatisch"},
    "save_all": {"zh_CN": "全部确认保存", "zh_TW": "全部確認保存", "en": "Save All", "ja": "すべて保存",
                 "ko": "모두 저장", "ru": "Сохранить всё", "fr": "Tout enregistrer", "de": "Alles speichern"},
    "local_only": {"zh_CN": "仅本地处理", "zh_TW": "僅本機處理", "en": "Local Only", "ja": "ローカルのみ",
                   "ko": "로컬만", "ru": "Только локально", "fr": "Local seulement", "de": "Nur lokal"},
    "stop": {"zh_CN": "停止", "zh_TW": "停止", "en": "Stop", "ja": "停止", "ko": "중지",
             "ru": "Стоп", "fr": "Arrêter", "de": "Stopp"},
    "auth": {"zh_CN": "真假鉴定", "zh_TW": "真假鑑定", "en": "Lossless Check", "ja": "ロスレス判定",
             "ko": "무손실 검사", "ru": "Проверка lossless", "fr": "Vérifier lossless", "de": "Lossless prüfen"},
    "cleanup": {"zh_CN": "清理假无损", "zh_TW": "清理假無損", "en": "Clean Fakes", "ja": "偽物を削除",
                "ko": "가짜 정리", "ru": "Удалить фейки", "fr": "Nettoyer les faux", "de": "Fakes löschen"},
    "more": {"zh_CN": "更多", "zh_TW": "更多", "en": "More", "ja": "その他", "ko": "더보기",
             "ru": "Ещё", "fr": "Plus", "de": "Mehr"},
    "panel": {"zh_CN": "参数", "zh_TW": "參數", "en": "Options", "ja": "設定", "ko": "옵션",
              "ru": "Параметры", "fr": "Options", "de": "Optionen"},
    "sidebar": {"zh_CN": "侧栏", "zh_TW": "側欄", "en": "Sidebar", "ja": "サイドバー",
                "ko": "사이드바", "ru": "Боковая панель", "fr": "Panneau latéral",
                "de": "Seitenleiste"},

    # 统计卡
    "stat_total": {"zh_CN": "曲目总数", "zh_TW": "曲目總數", "en": "Tracks", "ja": "曲数",
                   "ko": "트랙 수", "ru": "Треков", "fr": "Pistes", "de": "Titel"},
    "stat_lossless": {"zh_CN": "无损音源", "zh_TW": "無損音源", "en": "Lossless", "ja": "ロスレス",
                      "ko": "무손실", "ru": "Lossless", "fr": "Lossless", "de": "Lossless"},
    "stat_fake": {"zh_CN": "假无损", "zh_TW": "假無損", "en": "Fake", "ja": "偽ロスレス",
                  "ko": "가짜", "ru": "Фейк", "fr": "Faux", "de": "Fake"},
    "stat_done": {"zh_CN": "已完成", "zh_TW": "已完成", "en": "Done", "ja": "完了",
                  "ko": "완료", "ru": "Готово", "fr": "Terminé", "de": "Fertig"},
    "stat_review": {"zh_CN": "待确认", "zh_TW": "待確認", "en": "Review", "ja": "要確認",
                    "ko": "검토", "ru": "Проверить", "fr": "À vérifier", "de": "Prüfen"},
    "stat_failed": {"zh_CN": "失败", "zh_TW": "失敗", "en": "Failed", "ja": "失敗",
                    "ko": "실패", "ru": "Ошибки", "fr": "Échec", "de": "Fehler"},

    # 判定结论
    "verdict_true": {"zh_CN": "真无损", "zh_TW": "真無損", "en": "True lossless", "ja": "真ロスレス",
                     "ko": "진짜 무손실", "ru": "Настоящий lossless", "fr": "Vrai lossless", "de": "Echt lossless"},
    "verdict_dsd": {"zh_CN": "真 DSD", "zh_TW": "真 DSD", "en": "True DSD", "ja": "真 DSD",
                    "ko": "진짜 DSD", "ru": "Настоящий DSD", "fr": "Vrai DSD", "de": "Echtes DSD"},
    "verdict_fake": {"zh_CN": "假无损", "zh_TW": "假無損", "en": "Fake lossless", "ja": "偽ロスレス",
                     "ko": "가짜 무손실", "ru": "Фейк", "fr": "Faux lossless", "de": "Fake"},
    "verdict_suspect": {"zh_CN": "疑似假无损", "zh_TW": "疑似假無損", "en": "Suspected fake", "ja": "偽物の疑い",
                        "ko": "가짜 의심", "ru": "Подозрение на фейк", "fr": "Faux suspecté", "de": "Verdacht"},
    "verdict_upsampled": {"zh_CN": "疑似升频", "zh_TW": "疑似升頻", "en": "Upsampled", "ja": "アップサンプリング疑い",
                          "ko": "업샘플 의심", "ru": "Апсемплинг", "fr": "Suréchantillonné", "de": "Hochskaliert"},
    "verdict_upscaled": {"zh_CN": "疑似升位深", "zh_TW": "疑似升位深", "en": "Bit depth upscaled",
                         "ja": "ビット深度の水増し疑い", "ko": "비트 심도 업스케일 의심",
                         "ru": "Апскейлинг разрядности", "fr": "Résolution augmentée", "de": "Bit-Tiefe hochskaliert"},
    "verdict_fake_dsd": {"zh_CN": "疑似假 DSD", "zh_TW": "疑似假 DSD", "en": "Suspected fake DSD",
                         "ja": "偽 DSD の疑い", "ko": "가짜 DSD 의심", "ru": "Подозрение на фейк DSD",
                         "fr": "Faux DSD suspecté", "de": "Verdacht auf Fake-DSD"},
    "verdict_unknown": {"zh_CN": "无法判定", "zh_TW": "無法判定", "en": "Unknown", "ja": "判定不能",
                        "ko": "판정 불가", "ru": "Не определено", "fr": "Inconnu", "de": "Unbekannt"},

    # 判定筛选
    "filter_all": {"zh_CN": "全部判定", "zh_TW": "全部判定", "en": "All verdicts", "ja": "すべて",
                   "ko": "전체", "ru": "Все", "fr": "Tous", "de": "Alle"},
    "filter_suspect": {"zh_CN": "可疑（升频/升位深/低码）", "zh_TW": "可疑（升頻/升位深/低碼）", "en": "Suspicious",
                       "ja": "疑わしい", "ko": "의심", "ru": "Подозрительные", "fr": "Suspects", "de": "Verdächtig"},
    "filter_any": {"zh_CN": "假无损 + 可疑", "zh_TW": "假無損 + 可疑", "en": "Fake + Suspect",
                   "ja": "偽物+疑い", "ko": "가짜+의심", "ru": "Фейк + подозрение", "fr": "Faux + suspects", "de": "Fake + Verdacht"},

    # 语言 / 主题菜单
    "menu_language": {"zh_CN": "语言", "zh_TW": "語言", "en": "Language", "ja": "言語",
                      "ko": "언어", "ru": "Язык", "fr": "Langue", "de": "Sprache"},
    "menu_theme": {"zh_CN": "主题", "zh_TW": "主題", "en": "Theme", "ja": "テーマ",
                   "ko": "테마", "ru": "Тема", "fr": "Thème", "de": "Design"},

    # 消息框标准按钮（Qt 自带按钮文字不随界面语言切换，这里统一接管）
    "msg_ok": {"zh_CN": "确定", "zh_TW": "確定", "en": "OK", "ja": "OK",
               "ko": "확인", "ru": "ОК", "fr": "OK", "de": "OK"},
    "msg_cancel": {"zh_CN": "取消", "zh_TW": "取消", "en": "Cancel", "ja": "キャンセル",
                   "ko": "취소", "ru": "Отмена", "fr": "Annuler", "de": "Abbrechen"},
    "msg_yes": {"zh_CN": "是", "zh_TW": "是", "en": "Yes", "ja": "はい",
                "ko": "예", "ru": "Да", "fr": "Oui", "de": "Ja"},
    "msg_no": {"zh_CN": "否", "zh_TW": "否", "en": "No", "ja": "いいえ",
               "ko": "아니요", "ru": "Нет", "fr": "Non", "de": "Nein"},
    "msg_close": {"zh_CN": "关闭", "zh_TW": "關閉", "en": "Close", "ja": "閉じる",
                  "ko": "닫기", "ru": "Закрыть", "fr": "Fermer", "de": "Schließen"},
    "msg_save": {"zh_CN": "保存", "zh_TW": "儲存", "en": "Save", "ja": "保存",
                 "ko": "저장", "ru": "Сохранить", "fr": "Enregistrer", "de": "Speichern"},
    "msg_discard": {"zh_CN": "不保存", "zh_TW": "不儲存", "en": "Discard", "ja": "保存しない",
                    "ko": "저장 안 함", "ru": "Не сохранять", "fr": "Ne pas enregistrer", "de": "Verwerfen"},
    "msg_apply": {"zh_CN": "应用", "zh_TW": "套用", "en": "Apply", "ja": "適用",
                  "ko": "적용", "ru": "Применить", "fr": "Appliquer", "de": "Anwenden"},
    "msg_reset": {"zh_CN": "重置", "zh_TW": "重設", "en": "Reset", "ja": "リセット",
                  "ko": "재설정", "ru": "Сбросить", "fr": "Réinitialiser", "de": "Zurücksetzen"},

    # ---- 音质档位（列表列 + 悬浮提示 + 筛选下拉）----
    # DSD64/128/256/512 与 Hi-Res、CD 级是规格名或国际通用缩写，各国用户看到的
    # 就是这几个字母；强行翻译（如把 Hi-Res 译成 "Высокое разрешение"）反而让
    # 熟悉音频的人认不出来。所以这几个 8 语言同值。
    "DSD512": {"zh_CN": "DSD512", "zh_TW": "DSD512", "en": "DSD512", "ja": "DSD512",
               "ko": "DSD512", "ru": "DSD512", "fr": "DSD512", "de": "DSD512"},
    "DSD256": {"zh_CN": "DSD256", "zh_TW": "DSD256", "en": "DSD256", "ja": "DSD256",
               "ko": "DSD256", "ru": "DSD256", "fr": "DSD256", "de": "DSD256"},
    "DSD128": {"zh_CN": "DSD128", "zh_TW": "DSD128", "en": "DSD128", "ja": "DSD128",
               "ko": "DSD128", "ru": "DSD128", "fr": "DSD128", "de": "DSD128"},
    "DSD64": {"zh_CN": "DSD64", "zh_TW": "DSD64", "en": "DSD64", "ja": "DSD64",
              "ko": "DSD64", "ru": "DSD64", "fr": "DSD64", "de": "DSD64"},
    "Hi-Res": {"zh_CN": "Hi-Res", "zh_TW": "Hi-Res", "en": "Hi-Res", "ja": "Hi-Res",
               "ko": "Hi-Res", "ru": "Hi-Res", "fr": "Hi-Res", "de": "Hi-Res"},
    "CD 级": {"zh_CN": "CD 级", "zh_TW": "CD 級", "en": "CD", "ja": "CD",
              "ko": "CD", "ru": "CD", "fr": "CD", "de": "CD"},
    # 以下 3 档必须真翻译：它们是描述性词，不是规格名。
    # （``无损`` / ``有损`` 两个词条已在 ``ui_text_main.ROWS`` 的「表格列」组里，
    # 这里不重复登记 —— ``tr_text`` 先查 ``_UI_TEXT``，重复登记只会成为死代码。）
    "母带级": {"zh_CN": "母带级", "zh_TW": "母帶級", "en": "Master",
               "ja": "マスター", "ko": "마스터", "ru": "Мастер",
               "fr": "Master", "de": "Master"},
    "高码率有损": {"zh_CN": "高码率有损", "zh_TW": "高碼率有損", "en": "High-bitrate lossy",
                   "ja": "高ビットレート非可逆", "ko": "고비트레이트 손실",
                   "ru": "Сжатие с потерями, высокий битрейт",
                   "fr": "Avec perte, haut débit", "de": "Verlustbehaftet, hohe Bitrate"},
    "未知": {"zh_CN": "未知", "zh_TW": "未知", "en": "Unknown", "ja": "不明",
             "ko": "알 수 없음", "ru": "Неизвестно", "fr": "Inconnu", "de": "Unbekannt"},

    # ---- 音质筛选下拉（7 项）----
    # 文案刻意取短：这一行在 1040 最小窗下可用宽度只有 ~624px，还要塞搜索框、
    # 两个复选框、两个下拉。用户能从 tooltip（「该档及以上」）知道 "+" 的含义，
    # 折叠态的每个字都是成本。
    "全部音质": {"zh_CN": "全部音质", "zh_TW": "全部音質", "en": "All quality",
                 "ja": "すべての音質", "ko": "모든 음질",
                 "ru": "Любое качество", "fr": "Toutes qualités", "de": "Alle Qualitäten"},
    "仅 DSD": {"zh_CN": "仅 DSD", "zh_TW": "僅 DSD", "en": "DSD only",
               "ja": "DSD のみ", "ko": "DSD만", "ru": "Только DSD",
               "fr": "DSD uniquement", "de": "Nur DSD"},
    "母带+": {"zh_CN": "母带+", "zh_TW": "母帶+", "en": "Master+",
              "ja": "マスター+", "ko": "마스터+", "ru": "Мастер+",
              "fr": "Master+", "de": "Master+"},
    "Hi-Res+": {"zh_CN": "Hi-Res+", "zh_TW": "Hi-Res+", "en": "Hi-Res+",
                "ja": "Hi-Res+", "ko": "Hi-Res+", "ru": "Hi-Res+",
                "fr": "Hi-Res+", "de": "Hi-Res+"},
    "CD+": {"zh_CN": "CD+", "zh_TW": "CD+", "en": "CD+",
            "ja": "CD+", "ko": "CD+", "ru": "CD+", "fr": "CD+", "de": "CD+"},
    "按音质档位筛选列表（该档及以上）": {
        "zh_CN": "按音质档位筛选列表（该档及以上）",
        "zh_TW": "依音質等級篩選清單（該級及以上）",
        "en": "Filter by quality tier (this tier and above)",
        "ja": "音質ランクで絞り込み（このランク以上）",
        "ko": "음질 등급으로 필터(해당 등급 이상)",
        "ru": "Фильтр по классу качества (этот класс и выше)",
        "fr": "Filtrer par niveau de qualité (ce niveau et au-dessus)",
        "de": "Nach Qualitätsstufe filtern (diese Stufe und höher)",
    },
}

#: 主题名也进入翻译（供主题菜单显示）
for _key, _names in {
    "深空": ("深空", "深空", "Deep Space", "深宇宙", "딥 스페이스", "Глубокий космос", "Espace profond", "Weltraum"),
    "春": ("春", "春", "Spring", "春", "봄", "Весна", "Printemps", "Frühling"),
    "夏": ("夏", "夏", "Summer", "夏", "여름", "Лето", "Été", "Sommer"),
    "秋": ("秋", "秋", "Autumn", "秋", "가을", "Осень", "Automne", "Herbst"),
    "冬": ("冬", "冬", "Winter", "冬", "겨울", "Зима", "Hiver", "Winter"),
    "太极": ("太极", "太極", "Taiji", "太極", "태극", "Тайцзи", "Taiji", "Taiji"),
    "黑胶": ("黑胶", "黑膠", "Vinyl", "レコード", "바이닐", "Винил", "Vinyle", "Vinyl"),
    "海岸": ("海岸", "海岸", "Coast", "海岸", "해안", "Побережье", "Côte", "Küste"),
    "暮光": ("暮光", "暮光", "Twilight", "トワイライト", "황혼", "Сумерки", "Crépuscule", "Dämmerung"),
    "纸白": ("纸白", "紙白", "Paper", "紙白", "종이색", "Бумага", "Papier", "Papier"),
    "黑白极简": ("黑白极简", "黑白極簡", "Monochrome", "モノクロ", "흑백 미니멀", "Монохром", "Monochrome", "Monochrom"),
}.items():
    _TRANSLATIONS[f"theme:{_key}"] = dict(zip(LOCALE_NAMES, _names))


# ---------------------------------------------------------------- 播放词条（v1.6）
#
# 键前缀按架构文档 10.2：play_*（控制）、pl_*（队列）、lyr_*（歌词）、
# sig_*（信号路径）、eq_*（均衡器）、dev_*（设备/后端）。
#
# 行格式：key, 简体中文, 繁體中文, English, 日本語, 한국어, Русский, Français,
# Deutsch —— 与 ui_text_main.py 的 ROWS 写法一致，八语言齐全，漏一列会被
# zip 截断而不是悄悄少一个语言。
#
# 注意：这里同时喂给 tr(key) 与 tr_text(简体原文) 两条通路 —— 后者靠
# _source_map() 反查（值→zh_CN），所以界面里直接写 QLabel("播放中") 也能跟着
# 换语言，不必逐个改写成 tr("play_state_playing")。

_PLAYBACK_ROWS: tuple[tuple[str, ...], ...] = (
    # ---- 播放控制 ----
    ("play_play", "播放", "播放", "Play", "再生", "재생", "Воспроизвести", "Lire", "Wiedergabe"),
    ("play_pause", "暂停", "暫停", "Pause", "一時停止", "일시정지", "Пауза", "Pause", "Pause"),
    ("play_stop", "停止", "停止", "Stop", "停止", "정지", "Стоп", "Arrêter", "Stopp"),
    ("play_prev", "上一首", "上一首", "Previous", "前へ", "이전 곡", "Предыдущий", "Précédent", "Vorheriger Titel"),
    ("play_next", "下一首", "下一首", "Next", "次へ", "다음 곡", "Следующий", "Suivant", "Nächster Titel"),
    ("play_volume", "音量", "音量", "Volume", "音量", "음량", "Громкость", "Volume", "Lautstärke"),
    ("play_mute", "静音", "靜音", "Mute", "ミュート", "음소거", "Без звука", "Muet", "Stumm"),
    ("play_seek", "进度", "進度", "Position", "再生位置", "재생 위치", "Позиция", "Position", "Position"),
    ("play_loading", "载入中…", "載入中…", "Loading…", "読み込み中…", "불러오는 중…", "Загрузка…", "Chargement…", "Wird geladen…"),
    ("play_buffering", "缓冲中…", "緩衝中…", "Buffering…", "バッファリング中…", "버퍼링 중…", "Буферизация…", "Mise en mémoire tampon…", "Puffern…"),
    ("play_reconnect", "重新连接", "重新連線", "Reconnect", "再接続", "다시 연결", "Переподключить", "Reconnecter", "Neu verbinden"),
    ("play_no_device", "无可用输出设备", "無可用的輸出裝置", "No output device", "利用可能な出力デバイスがありません", "사용 가능한 출력 장치 없음", "Нет доступного устройства вывода", "Aucun périphérique de sortie", "Kein Ausgabegerät verfügbar"),
    ("play_disabled", "播放功能已关闭", "播放功能已關閉", "Playback disabled", "再生機能は無効です", "재생 기능 꺼짐", "Воспроизведение отключено", "Lecture désactivée", "Wiedergabe deaktiviert"),

    # ---- 状态 ----
    ("play_state_idle", "空闲", "閒置", "Idle", "待機", "대기", "Ожидание", "Inactif", "Bereit"),
    ("play_state_loading", "载入中", "載入中", "Loading", "読み込み中", "불러오는 중", "Загрузка", "Chargement", "Lädt"),
    ("play_state_playing", "播放中", "播放中", "Playing", "再生中", "재생 중", "Играет", "Lecture", "Wiedergabe läuft"),
    ("play_state_paused", "已暂停", "已暫停", "Paused", "一時停止中", "일시정지됨", "Пауза", "En pause", "Angehalten"),
    ("play_state_error", "播放错误", "播放錯誤", "Playback error", "再生エラー", "재생 오류", "Ошибка воспроизведения", "Erreur de lecture", "Wiedergabefehler"),

    # ---- 队列 ----
    ("pl_queue", "队列", "佇列", "Queue", "キュー", "대기열", "Очередь", "File d’attente", "Warteschlange"),
    ("pl_queue_empty", "队列为空", "佇列為空", "Queue is empty", "キューは空です", "대기열이 비어 있음", "Очередь пуста", "La file est vide", "Warteschlange ist leer"),
    ("pl_total", "总时长", "總時長", "Total length", "合計時間", "총 길이", "Общая длительность", "Durée totale", "Gesamtdauer"),
    ("pl_add_next", "下一首播放", "下一首播放", "Play next", "次に再生", "다음에 재생", "Играть следующим", "Lire ensuite", "Als Nächstes"),
    ("pl_add_last", "加入队列", "加入佇列", "Add to queue", "キューに追加", "대기열에 추가", "Добавить в очередь", "Ajouter à la file", "Zur Warteschlange"),
    ("pl_remove", "从队列移除", "從佇列移除", "Remove from queue", "キューから削除", "대기열에서 제거", "Убрать из очереди", "Retirer de la file", "Aus Warteschlange entfernen"),
    ("pl_clear", "清空队列", "清空佇列", "Clear queue", "キューを空にする", "대기열 비우기", "Очистить очередь", "Vider la file", "Warteschlange leeren"),
    ("pl_mode_sequential", "顺序播放", "順序播放", "Sequential", "順番に再生", "순차 재생", "По порядку", "Séquentiel", "Der Reihe nach"),
    ("pl_mode_shuffle", "随机播放", "隨機播放", "Shuffle", "シャッフル", "무작위 재생", "Перемешать", "Aléatoire", "Zufällig"),
    ("pl_mode_repeat_one", "单曲循环", "單曲循環", "Repeat one", "1 曲リピート", "한 곡 반복", "Повтор одной", "Répéter le titre", "Titel wiederholen"),
    ("pl_mode_repeat_all", "列表循环", "清單循環", "Repeat all", "全曲リピート", "전체 반복", "Повтор списка", "Répéter la liste", "Liste wiederholen"),
    ("pl_locate_playing", "定位到正在播放", "定位到正在播放", "Locate playing track", "再生中の曲へ移動", "재생 중인 곡으로 이동", "Перейти к играющему треку", "Aller au titre en lecture", "Zum laufenden Titel springen"),
    ("pl_no_playing", "当前没有正在播放的歌曲", "目前沒有正在播放的歌曲", "Nothing is playing right now", "再生中の曲はありません", "지금 재생 중인 곡이 없습니다", "Сейчас ничего не играет", "Aucun titre en lecture", "Aktuell läuft nichts"),

    # ---- 歌词 ----
    ("lyr_panel", "歌词", "歌詞", "Lyrics", "歌詞", "가사", "Текст песни", "Paroles", "Liedtext"),
    ("lyr_empty", "暂无歌词", "暫無歌詞", "No lyrics", "歌詞がありません", "가사 없음", "Текста нет", "Aucune parole", "Kein Liedtext"),
    ("lyr_offset", "歌词偏移", "歌詞偏移", "Lyrics offset", "歌詞オフセット", "가사 오프셋", "Смещение текста", "Décalage des paroles", "Liedtext-Versatz"),

    # ---- 信号路径 ----
    ("sig_panel", "信号路径", "訊號路徑", "Signal path", "信号経路", "신호 경로", "Путь сигнала", "Chemin du signal", "Signalweg"),
    ("sig_stage_source", "源文件", "來源檔案", "Source file", "ソースファイル", "원본 파일", "Исходный файл", "Fichier source", "Quelldatei"),
    ("sig_stage_decode", "解码器", "解碼器", "Decoder", "デコーダー", "디코더", "Декодер", "Décodeur", "Decoder"),
    ("sig_stage_format", "样本格式", "樣本格式", "Sample format", "サンプル形式", "샘플 형식", "Формат отсчётов", "Format des échantillons", "Sampleformat"),
    ("sig_stage_gain", "音量", "音量", "Gain", "ゲイン", "게인", "Усиление", "Gain", "Verstärkung"),
    ("sig_stage_eq", "均衡器", "等化器", "Equalizer", "イコライザー", "이퀄라이저", "Эквалайзер", "Égaliseur", "Entzerrer"),
    ("sig_stage_fade", "淡变/无缝", "淡變/無縫", "Fade / gapless", "フェード/ギャップレス", "페이드/갭리스", "Затухание/без пауз", "Fondu / sans pause", "Überblendung/Lückenlos"),
    ("sig_stage_resample", "重采样/声道", "重採樣/聲道", "Resample / channels", "リサンプル/チャンネル", "리샘플/채널", "Ресемплинг/каналы", "Rééchantillonnage / canaux", "Resampling/Kanäle"),
    ("sig_stage_output", "输出后端", "輸出後端", "Output backend", "出力バックエンド", "출력 백엔드", "Бэкенд вывода", "Backend de sortie", "Ausgabe-Backend"),
    ("sig_stage_device", "设备上报格式", "裝置回報格式", "Device format", "デバイス報告形式", "장치 보고 형식", "Формат устройства", "Format du périphérique", "Geräteformat"),
    ("sig_status_passthrough", "原样通过", "原樣通過", "Passed through", "そのまま通過", "그대로 통과", "Без изменений", "Transmis tel quel", "Unverändert durchgereicht"),
    ("sig_status_changed", "已改变", "已改變", "Changed", "変更あり", "변경됨", "Изменено", "Modifié", "Verändert"),
    ("sig_status_bypassed", "已旁路", "已旁路", "Bypassed", "バイパス", "바이패스", "Обход", "Contourné", "Umgangen"),
    ("sig_status_fallback", "已回退", "已回退", "Fell back", "フォールバック", "대체됨", "Откат", "Repli", "Zurückgefallen"),
    ("sig_status_error", "错误", "錯誤", "Error", "エラー", "오류", "Ошибка", "Erreur", "Fehler"),
    ("sig_int_pipeline_unavailable", "整数通路不可用（DSP 已启用，改用浮点）", "整數通路不可用（DSP 已啟用，改用浮點）", "Integer path unavailable (DSP enabled, using float)", "整数パスは使用不可（DSP 有効のため浮動小数点）", "정수 경로 사용 불가(DSP 활성, 부동소수 사용)", "Целочисленный путь недоступен (DSP включён, используется float)", "Chemin entier indisponible (DSP actif, float utilisé)", "Ganzzahlpfad nicht verfügbar (DSP aktiv, Float verwendet)"),
    ("sig_summary_no_change", "未做软件改动", "未做軟體改動", "No software change", "ソフト側の変更なし", "소프트웨어 변경 없음", "Без программных изменений", "Aucune modification logicielle", "Keine Software-Änderung"),
    ("sig_fallback_rate", "已重采样 {src}→{dst}（设备不支持源采样率）", "已重採樣 {src}→{dst}（裝置不支援來源取樣率）", "Resampled {src}→{dst} (device cannot do the source rate)", "{src}→{dst} にリサンプル（デバイスが元のレート非対応）", "{src}→{dst} 리샘플(장치가 원본 레이트 미지원)", "Ресемплинг {src}→{dst} (устройство не поддерживает исходную частоту)", "Rééchantillonné {src}→{dst} (périphérique incompatible)", "{src}→{dst} neu abgetastet (Gerät unterstützt Quellrate nicht)"),
    ("sig_untouched", "未做软件改动", "未做軟體改動", "No software change", "ソフト側の変更なし", "소프트웨어 변경 없음", "Без программных изменений", "Aucune modification logicielle", "Keine Software-Änderung"),
    ("sig_underruns", "欠载", "欠載", "Underruns", "アンダーラン", "언더런", "Прерывания", "Sous-alimentations", "Unterläufe"),
    ("sig_gain_db", "增益", "增益", "Gain", "ゲイン", "게인", "Усиление", "Gain", "Verstärkung"),

    # ---- 均衡器 ----
    ("eq_title", "均衡器", "等化器", "Equalizer", "イコライザー", "이퀄라이저", "Эквалайзер", "Égaliseur", "Entzerrer"),
    ("eq_bypass", "旁路", "旁路", "Bypass", "バイパス", "바이패스", "Обход", "Contourner", "Umgehen"),
    ("eq_preset", "预设", "預設", "Preset", "プリセット", "프리셋", "Пресет", "Préréglage", "Voreinstellung"),
    ("eq_snapshot_a", "A 快照", "A 快照", "Snapshot A", "スナップショット A", "스냅샷 A", "Снимок A", "Instantané A", "Snapshot A"),
    ("eq_snapshot_b", "B 快照", "B 快照", "Snapshot B", "スナップショット B", "스냅샷 B", "Снимок B", "Instantané B", "Snapshot B"),
    ("eq_flat", "平坦", "平坦", "Flat", "フラット", "평탄", "Ровно", "Plat", "Flach"),

    # ---- 设备 / 后端 ----
    ("dev_backend", "输出后端", "輸出後端", "Output backend", "出力バックエンド", "출력 백엔드", "Бэкенд вывода", "Backend de sortie", "Ausgabe-Backend"),
    ("dev_device", "输出设备", "輸出裝置", "Output device", "出力デバイス", "출력 장치", "Устройство вывода", "Périphérique de sortie", "Ausgabegerät"),
    ("dev_exclusive", "独占", "獨佔", "Exclusive", "排他", "독점", "Монопольно", "Exclusif", "Exklusiv"),
    ("dev_exclusive_busy", "设备忙（独占被占用）", "裝置忙碌（獨佔被佔用）", "Device busy (exclusive in use)", "デバイス使用中（排他モード）", "장치 사용 중(독점)", "Устройство занято (монопольный режим)", "Périphérique occupé (exclusif)", "Gerät belegt (exklusiv)"),
    ("dev_samplerate", "采样率", "取樣率", "Sample rate", "サンプルレート", "샘플레이트", "Частота дискретизации", "Fréquence d’échantillonnage", "Abtastrate"),
    ("dev_latency", "延迟", "延遲", "Latency", "レイテンシー", "지연", "Задержка", "Latence", "Latenz"),
    ("dev_backend_wasapi", "WASAPI", "WASAPI", "WASAPI", "WASAPI", "WASAPI", "WASAPI", "WASAPI", "WASAPI"),
    ("dev_backend_directsound", "DirectSound", "DirectSound", "DirectSound", "DirectSound", "DirectSound", "DirectSound", "DirectSound", "DirectSound"),
    ("dev_backend_mme", "MME", "MME", "MME", "MME", "MME", "MME", "MME", "MME"),
    ("dev_backend_wdmks", "WDM-KS", "WDM-KS", "WDM-KS", "WDM-KS", "WDM-KS", "WDM-KS", "WDM-KS", "WDM-KS"),

    # ---- 位完美话术边界（v1.7 §7，L3 永久禁止）----
    ("sig_l0_untouched", "未做软件改动", "未做軟體改動", "No software change", "ソフト側の変更なし", "소프트웨어 변경 없음", "Без программных изменений", "Aucune modification logicielle", "Keine Software-Änderung"),
    ("sig_l1_bypass_mixer", "已绕开系统混音器（系统混音 {mix} Hz · 本流 {rate} Hz）", "已繞開系統混音器（系統混音 {mix} Hz · 本流 {rate} Hz）", "System mixer bypassed (mix {mix} Hz · stream {rate} Hz)", "システムミキサーを迂回（ミックス {mix} Hz · 本ストリーム {rate} Hz）", "시스템 믹서 우회(믹스 {mix} Hz · 스트림 {rate} Hz)", "Системный микшер обойдён (микс {mix} Hz · поток {rate} Hz)", "Mixeur système contourné (mix {mix} Hz · flux {rate} Hz)", "Systemmixer umgangen (Mix {mix} Hz · Stream {rate} Hz)"),
    ("sig_l2_no_resample", "本进程未重采样、未改采样率、未加软件增益（{container} 位容器 / 有效位深 {depth} 位）", "本行程未重採樣、未改取樣率、未加軟體增益（{container} 位容器 / 有效位深 {depth} 位）", "This process did not resample, change rate or add gain ({container}-bit container / {depth}-bit effective)", "本プロセスはリサンプル・レート変更・ゲイン付加なし（{container} bit コンテナ / 有効 {depth} bit）", "이 프로세스는 리샘플·레이트 변경·게인 없음({container}비트 컨테이너 / 유효 {depth}비트)", "Процесс не делал ресемплинг, не менял частоту и не добавлял усиление ({container}-битный контейнер / {depth} бит)", "Ce processus n’a ni rééchantillonné, ni changé la fréquence, ni ajouté de gain (conteneur {container} bits / {depth} bits effectifs)", "Dieser Prozess hat nicht neu abgetastet, die Rate nicht geändert und keinen Gain hinzugefügt ({container}-Bit-Container / {depth} Bit effektiv)"),

    # ---- 后端优劣提示（设置面板「播放」页用）----
    ("dev_hint_mme", "推荐：可跟随源采样率（44.1k/48k/96k/192k）", "推薦：可跟隨來源取樣率（44.1k/48k/96k/192k）", "Recommended: follows the source rate (44.1k/48k/96k/192k)", "推奨：ソースのサンプルレートに追従（44.1k/48k/96k/192k）", "권장: 원본 샘플레이트 추종(44.1k/48k/96k/192k)", "Рекомендуется: следует частоте источника (44.1k/48k/96k/192k)", "Recommandé : suit la fréquence source (44,1k/48k/96k/192k)", "Empfohlen: folgt der Quellrate (44,1k/48k/96k/192k)"),
    ("dev_hint_directsound", "可跟随源采样率，延迟略高于 MME", "可跟隨來源取樣率，延遲略高於 MME", "Follows the source rate, slightly higher latency than MME", "ソースレートに追従、MME よりやや高遅延", "원본 레이트 추종, MME보다 지연 약간 높음", "Следует частоте источника, задержка чуть выше MME", "Suit la fréquence source, latence un peu plus élevée que MME", "Folgt der Quellrate, etwas höhere Latenz als MME"),
    ("dev_hint_wasapi", "共享模式会被系统混音到混音格式并重采样；独占可跟随源采样率", "共享模式會被系統混音到混音格式並重採樣；獨佔可跟隨來源取樣率", "Shared mode is mixed to the system mix format and resampled; exclusive follows the source rate", "共有モードはミックス形式に変換・リサンプルされます。排他ならソースレートに追従", "공유 모드는 시스템 믹스 형식으로 믹스·리샘플됩니다. 독점은 원본 레이트 추종", "В общем режиме звук микшируется в формат системы с ресемплингом; монопольный режим следует частоте источника", "En mode partagé, le mixage système rééchantillonne ; le mode exclusif suit la fréquence source", "Im Shared-Modus wird auf das Systemformat gemischt und neu abgetastet; exklusiv folgt der Quellrate"),

    # ---- 独占输出（v1.7）----
    ("dev_mode_shared", "共享（系统混音）", "共享（系統混音）", "Shared (system mixer)", "共有（システムミキサー）", "공유(시스템 믹서)", "Общий (системный микшер)", "Partagé (mixeur système)", "Geteilt (Systemmixer)"),
    ("dev_mode_exclusive", "独占", "獨佔", "Exclusive", "排他", "독점", "Монопольный", "Exclusif", "Exklusiv"),
    ("dev_mode_exclusive_strict", "独占（严格：不转换样本格式）", "獨佔（嚴格：不轉換樣本格式）", "Exclusive (strict: no format conversion)", "排他（厳格：形式変換なし）", "독점(엄격: 형식 변환 없음)", "Монопольный (строгий: без преобразования формата)", "Exclusif (strict : sans conversion)", "Exklusiv (streng: keine Formatwandlung)"),
    # 别名：设计文档/能力矩阵里叫 "strict"，面板代码叫 exclusive_strict，两个名字都要能取到
    ("dev_mode_strict", "独占（严格：不转换样本格式）", "獨佔（嚴格：不轉換樣本格式）", "Exclusive (strict: no format conversion)", "排他（厳格：形式変換なし）", "독점(엄격: 형식 변환 없음)", "Монопольный (строгий: без преобразования формата)", "Exclusif (strict : sans conversion)", "Exklusiv (streng: keine Formatwandlung)"),
    ("dev_mode_current", "当前模式：{mode}", "目前模式：{mode}", "Current mode: {mode}", "現在のモード：{mode}", "현재 모드: {mode}", "Текущий режим: {mode}", "Mode actuel : {mode}", "Aktueller Modus: {mode}"),
    ("dev_strict_unsupported", "本设备不支持严格独占（实测该设备各采样率均不可用），建议用宽松独占", "本裝置不支援嚴格獨佔（實測各取樣率均不可用），建議用寬鬆獨佔", "This device does not support strict exclusive mode (measured: no rate works); use loose exclusive", "このデバイスは厳格排他に対応していません（実測で全レート不可）。通常の排他をご利用ください", "이 장치에서는 엄격 독점을 지원하지 않습니다(실측: 모든 레이트 불가). 일반 독점 사용 권장", "Устройство не поддерживает строгий монопольный режим (замер: ни одна частота). Используйте обычный монопольный", "Cet appareil ne gère pas l’exclusif strict (mesuré : aucune fréquence) ; utilisez l’exclusif simple", "Dieses Gerät unterstützt keinen strengen Exklusivmodus (gemessen: keine Rate); bitte einfachen Exklusivmodus nutzen"),
    ("dev_strict_auto_downgraded", "本设备不支持严格独占，已自动改为「独占」", "本裝置不支援嚴格獨佔，已自動改為「獨佔」", "Strict exclusive is unsupported here; switched to exclusive", "厳格排他は未対応のため「排他」に切り替えました", "엄격 독점 미지원이라 ‘독점’으로 전환했습니다", "Строгий режим не поддерживается — переключено на монопольный", "Exclusif strict non pris en charge : passé en exclusif", "Streng exklusiv nicht unterstützt – auf exklusiv umgestellt"),
    ("dev_cap_disclaimer", "能力矩阵为零出声探测结果；个别设备存在「探测通过、开流被拒」的情况，程序会在起播时自动降级并在信号路径注明", "能力矩陣為零出聲探測結果；個別裝置存在「探測通過、開流被拒」的情況，程式會在起播時自動降級並在訊號路徑註明", "The matrix comes from silent probing; a few devices answer OK but refuse to open. Playback then degrades automatically and says so in the signal path", "能力表は無音プローブの結果です。まれに「プローブ成功・開流拒否」のデバイスがあり、その場合は起動時に自動降格し信号経路に明記します", "능력표는 무음 프로브 결과입니다. 일부 장치는 ‘프로브 성공·개방 거부’가 있어 재생 시 자동 강등하고 신호 경로에 표시합니다", "Матрица получена тихой проверкой; некоторые устройства отвечают «можно», но отказывают при открытии — тогда воспроизведение автоматически понижается с пометкой в пути сигнала", "La matrice provient d’une sonde silencieuse ; certains appareils répondent OK mais refusent l’ouverture : la lecture se dégrade alors automatiquement, signalé dans le chemin du signal", "Die Matrix stammt aus stiller Prüfung; manche Geräte melden OK, verweigern aber das Öffnen – die Wiedergabe stuft dann automatisch zurück und vermerkt es im Signalweg"),
    ("exclusive_notice_title", "输出模式已改为独占", "輸出模式已改為獨佔", "Output mode changed to exclusive", "出力モードを排他に変更しました", "출력 모드가 독점으로 변경되었습니다", "Режим вывода изменён на монопольный", "Mode de sortie passé en exclusif", "Ausgabemodus auf exklusiv geändert"),
    ("exclusive_notice_text", "已切换到「独占输出」：音源不再被系统混音重采样。请注意两点——① 独占会绕开 Windows 系统音量，此时调系统音量滑块无效，请用播放条上的软件音量滑块调节；② 播放期间其它程序（浏览器、会议软件）可能没声音，停止或暂停会立刻释放设备。", "已切換到「獨佔輸出」：音源不再被系統混音重採樣。請注意兩點——① 獨佔會繞開 Windows 系統音量，此時調系統音量滑桿無效，請用播放條上的軟體音量滑桿調節；② 播放期間其他程式（瀏覽器、會議軟體）可能沒聲音，停止或暫停會立刻釋放裝置。", "Switched to exclusive output: audio is no longer resampled by the system mixer. Note: ① exclusive bypasses the Windows system volume, so the system volume slider has no effect — use the software volume slider on the playback bar; ② other apps (browser, meeting software) may be silent during playback; stopping or pausing releases the device immediately.", "「排他出力」に切り替えました。① 排他は Windows のシステム音量を迂回するため、システム音量スライダーは効きません。再生バーのソフト音量スライダーで調整してください。② 再生中は他のアプリが無音になる場合があります。停止・一時停止で即座に解放します。", "‘독점 출력’으로 전환했습니다. ① 독점은 Windows 시스템 볼륨을 우회하므로 시스템 볼륨 슬라이더가 듣지 않습니다. 재생 바의 소프트 볼륨 슬라이더로 조절하세요. ② 재생 중 브라우저·회의 앱이 무음일 수 있으며 정지·일시정지 시 즉시 반납합니다.", "Переключено на монопольный вывод. ① Монопольный режим обходит системную громкость Windows, поэтому системный ползунок не действует — используйте ползунок программной громкости на панели воспроизведения. ② Другие программы могут быть без звука; остановка или пауза сразу освобождают устройство.", "Passage en sortie exclusive. ① L’exclusif contourne le volume système Windows : le curseur système n’agit plus, utilisez le curseur de volume logiciel de la barre de lecture. ② Les autres applications peuvent être muettes pendant la lecture ; l’arrêt ou la pause libère immédiatement l’appareil.", "Wechsel in den exklusiven Modus. ① Exklusiv umgeht die Windows-Systemlautstärke, der Systemregler wirkt nicht — nutzen Sie den Software-Lautstärkeregler in der Wiedergabeleiste. ② Andere Programme können während der Wiedergabe stumm sein; Stopp oder Pause geben das Gerät sofort frei"),
    ("exclusive_notice_keep", "继续使用独占", "繼續使用獨佔", "Keep exclusive", "排他のまま", "독점 유지", "Оставить монопольный", "Garder l’exclusif", "Exklusiv behalten"),
    ("exclusive_notice_back", "改回共享（推荐给会议/多任务用户）", "改回共享（推薦給會議/多工使用者）", "Switch back to shared (recommended for meetings/multitasking)", "共有に戻す（会議・マルチタスク向け）", "공유로 되돌리기(회의·멀티태스킹 권장)", "Вернуть общий режим (для встреч и многозадачности)", "Revenir au partagé (recommandé pour les réunions)", "Zurück zu geteilt (empfohlen für Meetings)"),
    ("dev_mode_strict_hint", "严格模式要求整数通路（int16/int32），开启后软件音量与 EQ 强制旁路", "嚴格模式要求整數通路（int16/int32），開啟後軟體音量與 EQ 強制旁路", "Strict mode requires an integer path (int16/int32); software volume and EQ are forced to bypass", "厳格モードは整数パス（int16/int32）必須。ソフト音量と EQ は強制バイパス", "엄격 모드는 정수 경로(int16/int32) 필요. 소프트 볼륨·EQ 강제 바이패스", "Строгий режим требует целочисленного пути (int16/int32); громкость и EQ принудительно в обход", "Le mode strict exige un chemin entier (int16/int32) ; volume logiciel et EQ forcés en contournement", "Strenger Modus erfordert Ganzzahlpfad (int16/int32); Software-Lautstärke und EQ zwangsweise umgangen"),
    ("dev_mode_strict_int_hint", "严格独占必须使用整数通路（float32 会被设备拒绝）", "嚴格獨佔必須使用整數通路（float32 會被裝置拒絕）", "Strict exclusive requires the integer path (float32 is rejected by the device)", "厳格排他は整数パス必須（float32 はデバイスに拒否されます）", "엄격 독점은 정수 경로 필수(float32는 장치가 거부)", "Строгий монопольный режим требует целочисленного пути (float32 устройство отклоняет)", "L’exclusif strict exige le chemin entier (float32 refusé par le périphérique)", "Streng exklusiv erfordert den Ganzzahlpfad (float32 wird abgelehnt)"),
    ("dev_hint_exclusive_wasapi_only", "仅 WASAPI 支持独占；当前后端下独占不可选", "僅 WASAPI 支援獨佔；目前後端下獨佔不可選", "Only WASAPI supports exclusive mode; unavailable on the current backend", "排他は WASAPI のみ。現在のバックエンドでは選択できません", "독점은 WASAPI만 지원. 현재 백엔드에서는 선택 불가", "Монопольный режим поддерживает только WASAPI; на текущем бэкенде недоступен", "Seul WASAPI gère l’exclusif ; indisponible sur le backend actuel", "Nur WASAPI unterstützt exklusiv; im aktuellen Backend nicht verfügbar"),
    ("dev_cap_title", "设备能力（零出声探测，本机实测）", "裝置能力（零出聲探測，本機實測）", "Device capabilities (silent probe, measured on this machine)", "デバイス能力（無音プローブ・本機実測）", "장치 능력(무음 프로브, 본机 실측)", "Возможности устройства (тихая проверка, замер на этой машине)", "Capacités du périphérique (sonde silencieuse, mesurées ici)", "Gerätefähigkeiten (stille Prüfung, hier gemessen)"),
    ("dev_cap_rate", "采样率", "取樣率", "Sample rate", "サンプルレート", "샘플레이트", "Частота", "Fréquence", "Abtastrate"),
    ("dev_cap_shared", "共享", "共享", "Shared", "共有", "공유", "Общий", "Partagé", "Geteilt"),
    ("dev_cap_exclusive", "独占", "獨佔", "Exclusive", "排他", "독점", "Монопольный", "Exclusif", "Exklusiv"),
    ("dev_cap_strict", "严格", "嚴格", "Strict", "厳格", "엄격", "Строгий", "Strict", "Streng"),
    ("dev_cap_unlocked", "本设备实测：独占可解锁 {rates}（共享模式下不可用）", "本裝置實測：獨佔可解鎖 {rates} Hz（共享模式下不可用）", "Measured on this device: exclusive unlocks {rates} (unavailable in shared mode)", "本機実測：排他で {rates} Hz が利用可能（共有では不可）", "본 장치 실측: 독점에서 {rates} Hz 사용 가능(공유 불가)", "Замер на этом устройстве: монопольный режим открывает {rates} Hz (в общем недоступно)", "Mesuré ici : l’exclusif débloque {rates} Hz (indisponible en partagé)", "Hier gemessen: exklusiv schaltet {rates} Hz frei (geteilt nicht verfügbar)"),
    ("dev_cap_none_unlocked", "本设备没有「仅独占可用」的采样率", "本裝置沒有「僅獨佔可用」的取樣率", "No rates are exclusive-only on this device", "このデバイスに排他専用レートはありません", "이 장치에 독점 전용 레이트 없음", "На этом устройстве нет частот, доступных только монопольно", "Aucune fréquence réservée à l’exclusif ici", "Keine nur-exklusiven Raten auf diesem Gerät"),
    ("dev_cap_not_probed", "尚未探测；点「重新探测此设备」查看能力矩阵", "尚未探測；點「重新探測此裝置」查看能力矩陣", "Not probed yet; click “Probe again” to see the matrix", "未プローブ。「再プローブ」で能力を表示", "아직 프로브 안 됨. ‘다시 프로브’로 능력 확인", "Ещё не проверено; нажмите «Проверить снова»", "Pas encore sondé ; cliquez sur « Sonder à nouveau »", "Noch nicht geprüft; „Erneut prüfen“ klicken"),
    ("dev_probe_again", "重新探测此设备", "重新探測此裝置", "Probe again", "再プローブ", "다시 프로브", "Проверить снова", "Sonder à nouveau", "Erneut prüfen"),
    ("dev_test_device", "测试此设备（播 1 秒静音）", "測試此裝置（播 1 秒靜音）", "Test device (1 s of silence)", "デバイスをテスト（1 秒無音）", "장치 테스트(1초 무음)", "Проверить устройство (1 с тишины)", "Tester le périphérique (1 s de silence)", "Gerät testen (1 s Stille)"),
    ("dev_testing", "正在测试…", "正在測試…", "Testing…", "テスト中…", "테스트 중…", "Проверка…", "Test en cours…", "Wird getestet…"),
    ("dev_test_ok", "测试通过：实际以 {rate} Hz（{mode}）打开", "測試通過：實際以 {rate} Hz（{mode}）開啟", "OK: opened at {rate} Hz ({mode})", "成功：{rate} Hz（{mode}）で開流", "성공: {rate} Hz({mode})로 열림", "Успешно: открыто на {rate} Hz ({mode})", "OK : ouvert à {rate} Hz ({mode})", "OK: mit {rate} Hz geöffnet ({mode})"),
    ("dev_test_failed", "测试失败：{reason}", "測試失敗：{reason}", "Failed: {reason}", "失敗：{reason}", "실패: {reason}", "Ошибка: {reason}", "Échec : {reason}", "Fehlgeschlagen: {reason}"),
    ("dev_no_output_device", "没有可用的输出设备", "沒有可用的輸出裝置", "No output device available", "利用可能な出力デバイスがありません", "사용 가능한 출력 장치 없음", "Нет доступного устройства вывода", "Aucun périphérique de sortie", "Kein Ausgabegerät verfügbar"),
    ("dev_hint_asio", "ASIO（需 ASIO 驱动）", "ASIO（需 ASIO 驅動）", "ASIO (requires ASIO driver)", "ASIO（ASIO ドライバーが必要）", "ASIO(ASIO 드라이버 필요)", "ASIO (нужен драйвер ASIO)", "ASIO (pilote ASIO requis)", "ASIO (ASIO-Treiber nötig)"),
    ("dev_hint_asio_missing", "当前 PortAudio 构建不含 ASIO；本版未启用（需替换 DLL，见 v1.7 说明）", "目前 PortAudio 組建不含 ASIO；本版未啟用（需替換 DLL，見 v1.7 說明）", "This PortAudio build has no ASIO; disabled in this version (DLL replacement needed, see v1.7 notes)", "この PortAudio ビルドに ASIO は含まれません（本版では無効。DLL 差し替えが必要）", "현재 PortAudio 빌드에 ASIO 없음(이 버전 비활성, DLL 교체 필요)", "В этой сборке PortAudio нет ASIO; в этой версии отключено (нужна замена DLL)", "Cette build de PortAudio n’inclut pas ASIO ; désactivé ici (remplacement de DLL requis)", "Diese PortAudio-Build enthält kein ASIO; in dieser Version deaktiviert (DLL-Austausch nötig)"),
    ("dev_hint_wdmks_experimental", "实验性后端，本机可能不可用；不参与独占与位完美话术", "實驗性後端，本機可能不可用；不參與獨佔與位完美話術", "Experimental backend; may be unavailable, and never used for exclusive claims", "実験的バックエンド。利用不可の場合あり。排他の説明には使用しません", "실험적 백엔드. 사용 불가할 수 있으며 독점 설명에 쓰지 않음", "Экспериментальный бэкенд; может быть недоступен и не используется в описании монопольного режима", "Backend expérimental ; peut être indisponible et jamais utilisé pour l’exclusif", "Experimentelles Backend; ggf. nicht verfügbar und nie für Exklusiv-Aussagen genutzt"),
    ("dev_hint_wdmks", "实验性后端，兼容性不保证", "實驗性後端，相容性不保證", "Experimental backend, compatibility not guaranteed", "実験的バックエンド（互換性非保証）", "실험적 백엔드, 호환성 미보장", "Экспериментальный бэкенд, совместимость не гарантируется", "Backend expérimental, compatibilité non garantie", "Experimentelles Backend, Kompatibilität nicht garantiert"),
    ("dev_hint_device_scoped", "留空表示使用系统默认设备。列表只显示当前后端的设备，换后端会自动刷新。", "留空表示使用系統預設設備。清單只顯示目前後端的設備，換後端會自動更新。", "Leave empty to use the system default device. Only devices of the current backend are listed; switching backends refreshes them.", "空欄ならシステム既定デバイスを使用します。一覧は現在のバックエンドのデバイスのみ表示し、切り替えると自動更新されます。", "비워 두면 시스템 기본 장치를 사용합니다. 목록에는 현재 백엔드의 장치만 표시되며 백엔드를 바꾸면 자동으로 갱신됩니다.", "Пустое значение — системное устройство по умолчанию. Список содержит только устройства текущего бэкенда и обновляется при его смене.", "Laissez vide pour utiliser le périphérique système par défaut. La liste ne montre que les périphériques du backend actuel et se rafraîchit lors du changement.", "Leer lassen verwendet das System-Standardgerät. Die Liste zeigt nur Geräte des aktuellen Backends und aktualisiert sich beim Wechsel automatisch."),
    ("dev_hint_multichannel", "⚠ 该设备在 WASAPI 下上报 {channels} 声道：{source} 声道音频可能直接开不了流（共享与独占都一样）。若播放失败，请把输出后端改为 MME 或 DirectSound，或换一台立体声设备。", "⚠ 該裝置在 WASAPI 下回報 {channels} 聲道：{source} 聲道音訊可能直接開不了流（共享與獨佔都一樣）。若播放失敗，請把輸出後端改為 MME 或 DirectSound，或換一台立體聲裝置。", "⚠ This device reports {channels} channels under WASAPI: {source}-channel audio may fail to open a stream at all (both shared and exclusive). If playback fails, switch the output backend to MME or DirectSound, or pick a stereo device.", "⚠ このデバイスは WASAPI で {channels} チャンネルを報告します。{source} チャンネルの音声はストリームを開けない場合があります（共有・排他とも）。再生できない場合は出力バックエンドを MME か DirectSound に変更するか、ステレオデバイスを選んでください。", "⚠ 이 장치는 WASAPI에서 {channels} 채널로 보고됩니다. {source} 채널 오디오는 스트림이 열리지 않을 수 있습니다(공유·독점 모두). 재생이 안 되면 출력 백엔드를 MME 또는 DirectSound로 바꾸거나 스테레오 장치를 선택하세요.", "⚠ Это устройство в WASAPI сообщает {channels} каналов: аудио с {source} каналами может вообще не открыть поток (и в общем, и в монопольном режиме). Если воспроизведение не запускается, переключите бэкенд на MME или DirectSound либо выберите стереоустройство.", "⚠ Ce périphérique déclare {channels} canaux sous WASAPI : l’audio en {source} canaux peut ne pas ouvrir de flux du tout (partagé comme exclusif). En cas d’échec, passez le backend de sortie à MME ou DirectSound, ou choisissez un périphérique stéréo.", "⚠ Dieses Gerät meldet unter WASAPI {channels} Kanäle: Audio mit {source} Kanälen öffnet möglicherweise gar keinen Stream (shared wie exklusiv). Wenn die Wiedergabe fehlschlägt, stellen Sie das Ausgabe-Backend auf MME oder DirectSound um oder wählen Sie ein Stereo-Gerät."),

    # ---- 无损/位完美相关措辞（措辞铁律 R2：只说「未做软件改动」）----
    ("play_lossless", "无损", "無損", "Lossless", "ロスレス", "무손실", "Lossless", "Lossless", "Lossless"),
    ("play_bit_perfect", "位完美", "位完美", "Bit-perfect mode", "ビットパーフェクト", "비트 퍼펙트", "Бит-в-бит", "Bit-perfect", "Bit-genau"),
    ("play_hires", "高解析", "高解析", "Hi-res", "ハイレゾ", "고해상도", "Hi-Res", "Haute résolution", "Hi-Res"),
    # ---- 关闭行为 / 托盘 / 迷你播放条（v1.7.1）----
    ("ui_close_action", "关闭窗口时", "關閉視窗時", "When closing the window", "ウィンドウを閉じるとき", "창을 닫을 때", "При закрытии окна", "À la fermeture de la fenêtre", "Beim Schließen des Fensters"),
    ("ui_close_tray", "收缩到托盘（音乐继续播放）", "收縮到托盤（音樂繼續播放）", "Minimize to tray (keep playing)", "トレイに格納（再生は続行）", "트레이로 최소화(재생 계속)", "Свернуть в трей (воспроизведение продолжится)", "Réduire dans la barre d’état (lecture poursuivie)", "In den Tray minimieren (Wiedergabe läuft weiter)"),
    ("ui_close_quit", "直接退出（停止播放）", "直接結束（停止播放）", "Quit (stop playback)", "終了する（再生停止）", "종료(재생 중지)", "Выйти (остановить воспроизведение)", "Quitter (arrêter la lecture)", "Beenden (Wiedergabe stoppen)"),
    ("ui_tray_show", "显示主窗口", "顯示主視窗", "Show main window", "メインウィンドウを表示", "주 창 표시", "Показать главное окно", "Afficher la fenêtre principale", "Hauptfenster anzeigen"),
    ("ui_tray_playpause", "播放 / 暂停", "播放 / 暫停", "Play / Pause", "再生 / 一時停止", "재생 / 일시정지", "Воспроизвести / Пауза", "Lecture / Pause", "Wiedergabe / Pause"),
    ("ui_tray_quit", "退出音序管家", "結束音序管家", "Quit SeqAudio Manager", "音序管家を終了", "音序管家 종료", "Выйти из SeqAudio Manager", "Quitter SeqAudio Manager", "SeqAudio Manager beenden"),
    ("ui_view_mini", "切换到迷你播放条", "切換到迷你播放條", "Switch to mini player", "ミニプレイヤーに切り替え", "미니 플레이어로 전환", "Переключиться на мини-плеер", "Passer au mini-lecteur", "Zum Mini-Player wechseln"),
    ("ui_view_main", "返回主界面", "返回主介面", "Back to main window", "メイン画面に戻る", "주 화면으로 돌아가기", "Вернуться в главное окно", "Revenir à la fenêtre principale", "Zurück zum Hauptfenster"),
    ("ui_mini_title", "迷你播放条", "迷你播放條", "Mini player", "ミニプレイヤー", "미니 플레이어", "Мини-плеер", "Mini-lecteur", "Mini-Player"),
    ("lyr_mini_empty", "暂无歌词", "暫無歌詞", "No lyrics", "歌詞がありません", "가사 없음", "Текста нет", "Aucune parole", "Kein Liedtext"),
    ("ui_playlist", "播放列表", "播放清單", "Playlists", "プレイリスト", "재생목록", "Плейлисты", "Listes de lecture", "Wiedergabelisten"),
    # ---- 迷你播放条（v1.7.2 重构：窗口三键 / 透明度 / 模式）----
    ("ui_mini_minimize", "最小化", "最小化", "Minimize", "最小化", "최소화", "Свернуть", "Réduire", "Minimieren"),
    ("ui_mini_maximize", "展开主界面", "展開主介面", "Expand to main window", "メイン画面に展開", "주 화면으로 펼치기", "Развернуть в главное окно", "Développer vers la fenêtre principale", "Zum Hauptfenster erweitern"),
    ("ui_mini_close", "关闭", "關閉", "Close", "閉じる", "닫기", "Закрыть", "Fermer", "Schließen"),
    ("ui_mini_opacity", "透明度", "透明度", "Opacity", "不透明度", "투명도", "Прозрачность", "Opacité", "Deckkraft"),
    ("ui_mini_volume", "音量", "音量", "Volume", "音量", "볼륨", "Громкость", "Volume", "Lautstärke"),
    ("ui_mini_prev", "上一曲", "上一曲", "Previous track", "前の曲", "이전 곡", "Предыдущий трек", "Piste précédente", "Vorheriger Titel"),
    ("ui_mini_next", "下一曲", "下一曲", "Next track", "次の曲", "다음 곡", "Следующий трек", "Piste suivante", "Nächster Titel"),
    ("ui_mini_play", "播放", "播放", "Play", "再生", "재생", "Воспроизвести", "Lecture", "Wiedergabe"),
    ("ui_mini_pause", "暂停", "暫停", "Pause", "一時停止", "일시정지", "Пауза", "Pause", "Pause"),
    ("ui_mini_stop", "停止", "停止", "Stop", "停止", "정지", "Стоп", "Arrêter", "Stopp"),
    ("ui_mini_mode", "播放模式", "播放模式", "Play mode", "再生モード", "재생 모드", "Режим воспроизведения", "Mode de lecture", "Wiedergabemodus"),
    ("ui_mini_mode_sequential", "顺序播放", "順序播放", "Sequential", "順次再生", "순차 재생", "По порядку", "Lecture séquentielle", "Der Reihe nach"),
    ("ui_mini_mode_repeat_one", "单曲循环", "單曲循環", "Repeat one", "1曲リピート", "한 곡 반복", "Повтор одной", "Répéter le titre", "Titel wiederholen"),
    ("ui_mini_mode_repeat_all", "列表循环", "列表循環", "Repeat all", "全曲リピート", "전체 반복", "Повтор списка", "Répéter la liste", "Liste wiederholen"),
    ("ui_mini_mode_shuffle", "随机播放", "隨機播放", "Shuffle", "シャッフル", "셔플", "Перемешать", "Aléatoire", "Zufällig"),
    ("ui_restored_from_tray", "已回到主窗口，播放未中断", "已回到主視窗，播放未中斷", "Back to main window; playback was never interrupted", "メイン画面に復帰しました。再生は継続中です", "주 창으로 돌아왔습니다. 재생은 중단되지 않았습니다", "Возврат в главное окно; воспроизведение не прерывалось", "Retour à la fenêtre principale ; lecture jamais interrompue", "Zurück im Hauptfenster; Wiedergabe lief ununterbrochen"),

    # ---- ASIO / DoP / 热插拔（v1.8.1）----
    # 这几条的文案是**可被断言的事实陈述**，不是营销话术：ASIO 项置灰时说的
    # 是「SD_ENABLE_ASIO 没生效」——那正是用户唯一能动手修的地方（重启程序），
    # 而不是含糊的「不可用」。
    ("dev_asio_unavailable", "当前 PortAudio 未启用 ASIO（SD_ENABLE_ASIO 未生效）", "目前 PortAudio 未啟用 ASIO（SD_ENABLE_ASIO 未生效）", "ASIO is not enabled in this PortAudio build (SD_ENABLE_ASIO not in effect)", "この PortAudio では ASIO が有効になっていません（SD_ENABLE_ASIO が未適用）", "현재 PortAudio에서 ASIO가 활성화되지 않았습니다(SD_ENABLE_ASIO 미적용)", "В этой сборке PortAudio ASIO не включён (SD_ENABLE_ASIO не сработал)", "ASIO n’est pas activé dans ce PortAudio (SD_ENABLE_ASIO sans effet)", "ASIO ist in diesem PortAudio nicht aktiv (SD_ENABLE_ASIO ohne Wirkung)"),
    ("dev_asio_switched_off", "本次以 --no-asio 启动，ASIO 已关闭；去掉该参数重启即可启用", "本次以 --no-asio 啟動，ASIO 已關閉；移除該參數重啟即可啟用", "Started with --no-asio: ASIO is off. Restart without that flag to enable it", "--no-asio 付きで起動したため ASIO は無効です。この引数を外して再起動すると有効になります", "--no-asio 로 실행되어 ASIO가 꺼져 있습니다. 이 인수를 빼고 다시 실행하면 켜집니다", "Запуск с --no-asio: ASIO отключён. Уберите этот флаг и перезапустите", "Démarré avec --no-asio : ASIO est désactivé. Relancez sans ce paramètre pour l’activer", "Mit --no-asio gestartet: ASIO ist aus. Ohne diesen Schalter neu starten, um es zu aktivieren"),
    ("dev_asio_load_failed", "ASIO 驱动库加载失败（安装包可能缺 libportaudio64bit-asio.dll），本次运行已自动改用普通音频构建；WASAPI / MME 不受影响", "ASIO 驅動庫載入失敗（安裝包可能缺少 libportaudio64bit-asio.dll），本次執行已自動改用一般音訊組建；WASAPI / MME 不受影響", "The ASIO driver library failed to load (the package may lack libportaudio64bit-asio.dll). This run uses the plain audio build; WASAPI / MME are unaffected", "ASIO ドライバーライブラリの読み込みに失敗しました（libportaudio64bit-asio.dll が同梱されていない可能性）。今回は通常のオーディオビルドで動作し、WASAPI / MME は影響を受けません", "ASIO 드라이버 라이브러리를 불러오지 못했습니다(패키지에 libportaudio64bit-asio.dll 누락 가능). 이번 실행은 일반 오디오 빌드를 사용하며 WASAPI / MME는 영향 없습니다", "Не удалось загрузить библиотеку драйвера ASIO (возможно, в пакете нет libportaudio64bit-asio.dll). Запуск идёт на обычной сборке; WASAPI / MME работают", "Échec du chargement de la bibliothèque ASIO (le paquet n’inclut peut-être pas libportaudio64bit-asio.dll). Cette session utilise la version audio standard ; WASAPI / MME ne sont pas affectés", "ASIO-Treiberbibliothek konnte nicht geladen werden (im Paket fehlt evtl. libportaudio64bit-asio.dll). Dieser Lauf nutzt die normale Audio-Version; WASAPI / MME sind nicht betroffen"),
    ("dev_asio_probe_failed", "检测到 ASIO 驱动，但没有可通过探测的 ASIO 设备（可能被其它程序独占）；关闭占用它的程序后会自动恢复", "偵測到 ASIO 驅動，但沒有可通過探測的 ASIO 裝置（可能被其它程式獨佔）；關閉佔用它的程式後會自動恢復", "An ASIO driver was found, but no ASIO device passed the probe (it may be held by another program); it recovers automatically once that program is closed", "ASIO ドライバーは検出されましたが、プローブを通過する ASIO デバイスがありません（他のプログラムが占有中の可能性）。占有を解除すると自動的に復帰します", "ASIO 드라이버는 감지되었으나 프로브를 통과하는 ASIO 장치가 없습니다(다른 프로그램이 점유 중일 수 있음). 점유를 해제하면 자동 복구됩니다", "Обнаружен драйвер ASIO, но ни одно устройство не прошло проверку (возможно, занято другой программой); восстановится автоматически после её закрытия", "Un pilote ASIO a été détecté, mais aucun périphérique ASIO n’a passé la vérification (peut-être occupé par un autre programme) ; récupération automatique une fois fermé", "Ein ASIO-Treiber wurde gefunden, aber kein ASIO-Gerät hat die Prüfung bestanden (evtl. von einem anderen Programm belegt); erholt sich nach dem Schließen automatisch"),
    ("dev_asio_no_device", "无可用 ASIO 设备", "無可用 ASIO 裝置", "No ASIO device available", "利用可能な ASIO デバイスがありません", "사용 가능한 ASIO 장치가 없습니다", "Нет доступного устройства ASIO", "Aucun périphérique ASIO disponible", "Kein ASIO-Gerät verfügbar"),
    ("dev_asio_mode_note", "ASIO 驱动独占设备：输出模式固定为「独占」，无需选择三档", "ASIO 驅動獨佔裝置：輸出模式固定為「獨佔」，無需選擇三檔", "ASIO drivers own the device: the mode is always exclusive, no three-way choice", "ASIO ドライバーはデバイスを占有します。出力モードは常に排他で、三択は不要です", "ASIO 드라이버는 장치를 독점합니다. 출력 모드는 항상 독점이며 세 가지 선택이 필요 없습니다", "Драйвер ASIO монопольно владеет устройством: режим всегда монопольный, выбор из трёх не нужен", "Les pilotes ASIO possèdent l’appareil : le mode est toujours exclusif, pas de choix à trois", "ASIO-Treiber besitzen das Gerät: Modus immer exklusiv, keine Drei-Wege-Wahl"),
    ("dev_asio_detected", "已检测到 ASIO 驱动（{driver}）。未自动切换后端，需要时请在「参数 → 输出后端」里选 ASIO", "已偵測到 ASIO 驅動（{driver}）。未自動切換後端，需要時請在「參數 → 輸出後端」選擇 ASIO", "ASIO driver detected ({driver}). The backend was not switched automatically — pick ASIO under Options → Output backend if you want it", "ASIO ドライバーを検出しました（{driver}）。バックエンドは自動変更していません。必要なら「設定 → 出力バックエンド」で ASIO を選んでください", "ASIO 드라이버를 감지했습니다({driver}). 백엔드는 자동 전환하지 않았습니다. 필요하면 ‘옵션 → 출력 백엔드’에서 ASIO를 선택하세요", "Обнаружен драйвер ASIO ({driver}). Бэкенд не переключён автоматически — при необходимости выберите ASIO в «Параметры → Бэкенд вывода»", "Pilote ASIO détecté ({driver}). Le backend n’a pas été changé automatiquement — choisissez ASIO dans « Options → Backend de sortie » si besoin", "ASIO-Treiber erkannt ({driver}). Das Backend wurde nicht automatisch umgestellt – bei Bedarf unter „Optionen → Ausgabe-Backend“ ASIO wählen"),
    ("dev_dop_switch", "DSD 直出（DoP，需设备支持 176.4/352.8 kHz 载体）", "DSD 直出（DoP，需裝置支援 176.4/352.8 kHz 載波）", "Direct DSD (DoP; needs a 176.4/352.8 kHz carrier)", "DSD ダイレクト出力（DoP。176.4/352.8 kHz のキャリアが必要）", "DSD 직접 출력(DoP, 176.4/352.8 kHz 캐리어 필요)", "Прямой DSD (DoP; нужен носитель 176,4/352,8 кГц)", "DSD direct (DoP ; nécessite une porteuse 176,4/352,8 kHz)", "Direktes DSD (DoP; benötigt 176,4/352,8 kHz Träger)"),
    ("dev_dop_volume_note", "音量由驱动控制（DoP 期间软件音量与 EQ 已旁路）", "音量由驅動控制（DoP 期間軟體音量與 EQ 已旁路）", "Volume is controlled by the driver (software volume and EQ are bypassed during DoP)", "音量はドライバーが制御します（DoP 中はソフト音量と EQ をバイパス）", "볼륨은 드라이버가 제어합니다(DoP 중 소프트 볼륨과 EQ는 바이패스)", "Громкостью управляет драйвер (во время DoP программная громкость и EQ обходятся)", "Le volume est contrôlé par le pilote (volume logiciel et EQ contournés pendant DoP)", "Lautstärke steuert der Treiber (während DoP sind Software-Lautstärke und EQ umgangen)"),
    ("dev_dop_fallback", "载体率不可用或直出未启用时自动回退 PCM，并在信号路径标注（不静默降级）", "載波率不可用或直出未啟用時自動回退 PCM，並在訊號路徑標註（不靜默降級）", "Falls back to PCM when the carrier rate is unavailable or direct output is off — always noted in the signal path", "キャリアレートが使えない、または直接出力が無効なときは PCM にフォールバックし、信号経路に明記します", "캐리어 레이트를 쓸 수 없거나 직접 출력이 꺼져 있으면 PCM으로 대체하며 신호 경로에 표시합니다", "При недоступной частоте носителя или выключенном прямом выводе — откат на PCM с пометкой в пути сигнала", "Repli sur PCM si la porteuse est indisponible ou la sortie directe désactivée, toujours signalé dans le chemin du signal", "Rückfall auf PCM, wenn die Trägerrate fehlt oder Direktausgabe aus ist – stets im Signalweg vermerkt"),
    ("dev_lost_notice", "输出设备已断开，已回落系统默认设备", "輸出裝置已斷開，已回落系統預設裝置", "The output device was disconnected; falling back to the system default device", "出力デバイスが切断されました。システム既定のデバイスに戻します", "출력 장치가 끊겼습니다. 시스템 기본 장치로 대체합니다", "Устройство вывода отключено — переключаюсь на системное по умолчанию", "Périphérique de sortie déconnecté ; retour au périphérique système par défaut", "Ausgabegerät getrennt; Rückfall auf das System-Standardgerät"),
    ("decode_dop_detail", "DSD{dsd} → DoP{dop} @{rate} Hz（{ch} ch）", "DSD{dsd} → DoP{dop} @{rate} Hz（{ch} ch）", "DSD{dsd} → DoP{dop} @{rate} Hz ({ch} ch)", "DSD{dsd} → DoP{dop} @{rate} Hz（{ch} ch）", "DSD{dsd} → DoP{dop} @{rate} Hz({ch} ch)", "DSD{dsd} → DoP{dop} @{rate} Гц ({ch} кан.)", "DSD{dsd} → DoP{dop} @{rate} Hz ({ch} canaux)", "DSD{dsd} → DoP{dop} @{rate} Hz ({ch} Kanäle)"),
    ("status_badge_dsd", "DSD", "DSD", "DSD", "DSD", "DSD", "DSD", "DSD", "DSD"),
    ("status_badge_dsd_pcm", "DSD→PCM", "DSD→PCM", "DSD→PCM", "DSD→PCM", "DSD→PCM", "DSD→PCM", "DSD→PCM", "DSD→PCM"),
)

for _row in _PLAYBACK_ROWS:
    _TRANSLATIONS[_row[0]] = dict(zip(LOCALE_NAMES, _row[1:]))


# ---------------------------------------------------------------- 一键去重（v1.9）
#
# 与 _PLAYBACK_ROWS 同一套路：一条 = 键 + 八语言，漏一列会被 zip 截断而不是
# 悄悄少一个语言。这些词条**不是**为了"翻得漂亮"，而是因为去重对话框里的每一句
# 都在描述风险（默认只进回收站、每组至少留一个、彻底删除不可恢复），用户看不懂
# 就会误操作。
_DEDUP_ROWS: tuple[tuple[str, ...], ...] = (
    ("dedup", "一键去重", "一鍵去重", "Find Duplicates", "重複を検出",
     "중복 찾기", "Поиск дубликатов", "Doublons", "Duplikate finden"),
    ("dedup_hint", "默认只移入回收站，可随时还原；每组至少保留 1 个文件。",
     "預設只移至回收站，可隨時還原；每組至少保留 1 個檔案。",
     "Files go to the Recycle Bin by default and can be restored; at least one file per group is kept.",
     "既定ではごみ箱に移すだけで元に戻せます。各グループに最低 1 ファイルは残ります。",
     "기본적으로 휴지통으로 이동하며 언제든 복원할 수 있습니다. 그룹마다 최소 1개 파일은 남습니다.",
     "По умолчанию файлы перемещаются в корзину и могут быть восстановлены; в каждой группе остаётся минимум один файл.",
     "Les fichiers vont à la corbeille par défaut et sont restaurables ; au moins un fichier par groupe est conservé.",
     "Dateien gehen standardmäßig in den Papierkorb und sind wiederherstellbar; pro Gruppe bleibt mindestens eine Datei."),
    ("dedup_tip_recycle", "按音频内容指纹找出重复歌曲，默认只移入回收站",
     "依音訊內容指紋找出重複歌曲，預設只移至回收站",
     "Finds duplicate songs by audio fingerprint; only moves them to the Recycle Bin by default",
     "音声指紋で重複曲を検出します。既定ではごみ箱に移すだけです",
     "오디오 지문으로 중복 곡을 찾습니다. 기본적으로 휴지통으로만 이동합니다",
     "Находит дубликаты по звуковому отпечатку; по умолчанию только в корзину",
     "Trouve les doublons par empreinte audio ; envoi à la corbeille uniquement par défaut",
     "Findet Duplikate per Audio-Fingerprint; verschiebt sie standardmäßig nur in den Papierkorb"),
    ("dedup_phase_build", "构建比较节点", "建立比較節點",
     "Building comparison nodes", "比較ノードの構築",
     "비교 노드 구성", "Построение узлов сравнения",
     "Construction des nœuds de comparaison", "Vergleichsknoten aufbauen"),
    ("dedup_phase_hash", "字节抽样哈希", "位元組取樣雜湊",
     "Byte sample hashing", "バイト標本ハッシュ",
     "바이트 샘플 해시", "Хеширование выборки байтов",
     "Hachage d’échantillons d’octets", "Byte-Stichproben-Hash"),
    ("dedup_phase_fingerprint", "内容指纹", "內容指紋",
     "Content fingerprint", "内容指紋",
     "콘텐츠 지문", "Отпечаток содержимого",
     "Empreinte du contenu", "Inhalts-Fingerprint"),
    ("dedup_phase_meta", "标签与文件名", "標籤與檔案名稱",
     "Tags and file names", "タグとファイル名",
     "태그 및 파일 이름", "Теги и имена файлов",
     "Balises et noms de fichiers", "Tags und Dateinamen"),
    # 阶段文案的序号由 ``dedup_phase_prefix`` 拼，**不再写进上面四条译文**：
    # 译文里带死序号（旧版写死「N/4」）时，阶段数一变就要改 8 种语言，
    # 漏改一处就是永久错号 —— 加 D0 让阶段从 4 变 5 时正是这种情况。
    ("dedup_phase_acoustid", "指纹库匹配", "指紋資料庫比對",
     "Fingerprint database lookup", "指紋データベース照合",
     "지문 데이터베이스 대조", "Поиск по базе отпечатков",
     "Recherche dans la base d’empreintes", "Fingerprint-Datenbankabgleich"),
    ("dedup_phase_prefix", "阶段 {n}/{total} · {name}", "階段 {n}/{total} · {name}",
     "Step {n}/{total} · {name}", "ステップ {n}/{total} · {name}",
     "단계 {n}/{total} · {name}", "Этап {n}/{total} · {name}",
     "Étape {n}/{total} · {name}", "Schritt {n}/{total} · {name}"),
    ("dedup_progress", "阶段 {phase} · {done}/{total} · 已发现 {groups} 组",
     "階段 {phase} · {done}/{total} · 已發現 {groups} 組",
     "Step {phase} · {done}/{total} · {groups} groups found",
     "ステップ {phase} · {done}/{total} · {groups} グループ検出",
     "단계 {phase} · {done}/{total} · {groups}개 그룹 발견",
     "Этап {phase} · {done}/{total} · найдено групп: {groups}",
     "Étape {phase} · {done}/{total} · {groups} groupes trouvés",
     "Schritt {phase} · {done}/{total} · {groups} Gruppen gefunden"),
    ("dedup_tier_d1", "完全相同", "完全相同", "Identical", "完全一致",
     "완전 동일", "Идентичные", "Identiques", "Identisch"),
    ("dedup_tier_d2", "同源", "同源", "Same recording", "同一音源",
     "동일 음원", "Тот же исходник", "Même enregistrement", "Gleiche Aufnahme"),
    ("dedup_tier_d3", "疑似同曲", "疑似同曲", "Likely same song", "同一曲の疑い",
     "같은 곡 의심", "Вероятно та же песня", "Même morceau probable", "Wahrscheinlich gleicher Titel"),
    ("dedup_tier_d4", "疑似副本", "疑似副本", "Likely copy", "コピーの疑い",
     "복사본 의심", "Вероятно копия", "Copie probable", "Wahrscheinlich Kopie"),
    ("dedup_keep", "保留", "保留", "Keep", "保持", "유지", "Оставить", "Garder", "Behalten"),
    ("dedup_process", "处理", "處理", "Process", "処理", "처리", "Обработать", "Traiter", "Verarbeiten"),
    ("dedup_audition", "试听 10 秒", "試聽 10 秒", "Preview 10 s", "10 秒試聴",
     "10초 미리듣기", "Прослушать 10 с", "Écouter 10 s", "10 s anhören"),
    ("dedup_locate", "定位", "定位", "Locate", "場所を開く", "위치 열기",
     "Показать в папке", "Localiser", "Im Ordner zeigen"),
    ("dedup_locate_failed", "无法打开文件所在位置", "無法開啟檔案所在位置",
     "Could not open the file location", "ファイルの場所を開けません",
     "파일 위치를 열 수 없습니다", "Не удалось открыть папку с файлом",
     "Impossible d'ouvrir l'emplacement", "Dateipfad konnte nicht geöffnet werden"),
    ("dedup_spectrum", "频谱", "頻譜", "Spectrum", "スペクトル", "스펙트럼",
     "Спектр", "Spectre", "Spektrum"),
    ("dedup_set_keep", "设为保留", "設為保留", "Set as keeper", "保持対象にする",
     "유지 항목으로 지정", "Сделать основным", "Définir comme conservé", "Als Keeper setzen"),
    ("dedup_keep_all", "全部设为保留", "全部設為保留", "Keep all in group", "すべて保持",
     "모두 유지", "Оставить все", "Tout garder", "Alle behalten"),
    ("dedup_filter_strong", "仅看强判", "僅看強判", "Strong only", "確実のみ",
     "확실한 것만", "Только надёжные", "Sûrs seulement", "Nur sichere"),
    ("dedup_filter_all", "全部", "全部", "All", "すべて", "전체", "Все", "Tous", "Alle"),
    ("dedup_select_strong", "勾选全部强判组", "勾選全部強判組", "Select all strong groups",
     "確実なグループをすべて選択", "확실한 그룹 모두 선택",
     "Отметить все надёжные группы", "Sélectionner les groupes sûrs", "Alle sicheren Gruppen wählen"),
    ("dedup_clear_checks", "清空勾选", "清空勾選", "Clear checks", "選択を解除",
     "선택 해제", "Снять отметки", "Tout décocher", "Auswahl aufheben"),
    ("dedup_execute", "执行清理", "執行清理", "Clean up", "整理を実行",
     "정리 실행", "Очистить", "Nettoyer", "Aufräumen"),
    ("dedup_mode_title", "处理方式", "處理方式", "Action", "処理方法",
     "처리 방식", "Способ обработки", "Mode de traitement", "Vorgehensweise"),
    ("dedup_mode_recycle", "移入回收站（推荐）—— 可在资源管理器「回收站」中还原",
     "移至回收站（建議）—— 可在檔案總管「回收站」中還原",
     "Move to Recycle Bin (recommended) — restorable from Explorer",
     "ごみ箱に移動（推奨）—— エクスプローラーのごみ箱から復元できます",
     "휴지통으로 이동(권장) — 탐색기 휴지통에서 복원할 수 있습니다",
     "В корзину (рекомендуется) — восстанавливается из Проводника",
     "Vers la corbeille (recommandé) — restaurable depuis l’Explorateur",
     "In den Papierkorb (empfohlen) — im Explorer wiederherstellbar"),
    ("dedup_mode_quarantine", "移入软件隔离区 —— 可在「隔离区」窗口里一键还原",
     "移至軟體隔離區 —— 可在「隔離區」視窗一鍵還原",
     "Move to the app quarantine — restore in one click from the Quarantine window",
     "アプリの隔離領域へ移動 —— 「隔離領域」画面から一括復元できます",
     "앱 격리 구역으로 이동 — 격리 구역 창에서 한 번에 복원합니다",
     "В карантин приложения — восстановление одним щелчком в окне «Карантин»",
     "Vers la quarantaine de l’app — restauration en un clic",
     "In die App-Quarantäne — mit einem Klick wiederherstellbar"),
    ("dedup_mode_delete", "彻底删除 —— 不经过回收站，无法恢复",
     "徹底刪除 —— 不經回收站，無法復原",
     "Delete permanently — bypasses the Recycle Bin, cannot be undone",
     "完全削除 —— ごみ箱を経由せず、復元できません",
     "완전 삭제 — 휴지통을 거치지 않으며 복원할 수 없습니다",
     "Удалить навсегда — минуя корзину, без восстановления",
     "Supprimer définitivement — sans corbeille, irréversible",
     "Endgültig löschen — am Papierkorb vorbei, nicht wiederherstellbar"),
    ("dedup_confirm_delete", "我确认这些文件确实不需要了，并且理解彻底删除无法恢复",
     "我確認這些檔案確實不需要了，並理解徹底刪除無法復原",
     "I confirm these files are no longer needed and that permanent deletion cannot be undone",
     "これらのファイルが不要であり、完全削除が復元できないことを理解しました",
     "이 파일들이 더 이상 필요 없으며 완전 삭제는 복원할 수 없음을 확인합니다",
     "Подтверждаю, что эти файлы не нужны и удаление необратимо",
     "Je confirme que ces fichiers sont inutiles et que la suppression est irréversible",
     "Ich bestätige, dass diese Dateien nicht mehr benötigt werden und Löschen endgültig ist"),
    ("dedup_companion_hint", "同名的 .lrc / .cue / .log / .txt 会跟随音频一起处理，避免留下孤儿文件。",
     "同名的 .lrc / .cue / .log / .txt 會跟隨音訊一起處理，避免留下孤兒檔案。",
     "Companion .lrc / .cue / .log / .txt files are handled together with the audio.",
     "同名の .lrc / .cue / .log / .txt も一緒に処理し、孤立ファイルを残しません。",
     "같은 이름의 .lrc / .cue / .log / .txt 파일도 함께 처리합니다.",
     "Одноимённые .lrc / .cue / .log / .txt обрабатываются вместе с аудио.",
     "Les fichiers .lrc / .cue / .log / .txt associés suivent l’audio.",
     "Gleichnamige .lrc / .cue / .log / .txt werden mitbehandelt."),
    ("dedup_must_keep_one", "每组必须至少保留一个文件", "每組必須至少保留一個檔案",
     "Each group must keep at least one file", "各グループに最低 1 ファイル必要です",
     "그룹마다 최소 1개 파일을 남겨야 합니다", "В каждой группе должен остаться хотя бы один файл",
     "Chaque groupe doit conserver au moins un fichier",
     "Jede Gruppe muss mindestens eine Datei behalten"),
    ("dedup_result_summary", "去重完成：成功 {ok} / 失败 {failed} / 释放 {size}",
     "去重完成：成功 {ok} / 失敗 {failed} / 釋放 {size}",
     "Deduplication finished: {ok} done / {failed} failed / {size} freed",
     "重複整理が完了：成功 {ok} / 失敗 {failed} / 解放 {size}",
     "중복 정리 완료: 성공 {ok} / 실패 {failed} / 확보 {size}",
     "Дедупликация завершена: успешно {ok} / ошибок {failed} / освобождено {size}",
     "Dédoublonnage terminé : {ok} réussis / {failed} échecs / {size} libérés",
     "Duplikate bereinigt: {ok} erledigt / {failed} fehlgeschlagen / {size} frei"),
    ("dedup_export", "导出清单…", "匯出清單…", "Export list…", "リストを書き出す…",
     "목록 내보내기…", "Экспорт списка…", "Exporter la liste…", "Liste exportieren…"),
    ("dedup_open_quarantine", "打开隔离区", "開啟隔離區", "Open quarantine",
     "隔離領域を開く", "격리 구역 열기", "Открыть карантин", "Ouvrir la quarantaine",
     "Quarantäne öffnen"),
    ("dedup_cancelled", "扫描未完成", "掃描未完成", "Scan incomplete", "スキャン未完了",
     "스캔 미완료", "Сканирование не завершено", "Analyse incomplète", "Scan unvollständig"),
    ("dedup_need_ffmpeg", "内容指纹需要 ffmpeg 解码。当前未找到 ffmpeg，只能按标签与文件名判定。",
     "內容指紋需要 ffmpeg 解碼。目前找不到 ffmpeg，只能依標籤與檔名判定。",
     "Content fingerprints need ffmpeg. It was not found, so only tags and file names are compared.",
     "内容指紋には ffmpeg が必要です。見つからないため、タグとファイル名のみで判定します。",
     "콘텐츠 지문에는 ffmpeg가 필요합니다. 찾을 수 없어 태그와 파일명만 비교합니다.",
     "Для отпечатков нужен ffmpeg. Он не найден — сравниваются только теги и имена файлов.",
     "Les empreintes nécessitent ffmpeg. Introuvable : seuls les tags et noms sont comparés.",
     "Für Fingerprints wird ffmpeg benötigt. Nicht gefunden – nur Tags und Dateinamen werden verglichen."),
    ("dedup_fallback_meta_only", "已降级为标签/文件名判定（未找到 ffmpeg）",
     "已降級為標籤/檔名判定（找不到 ffmpeg）",
     "Degraded to tag/file-name matching (ffmpeg not found)",
     "タグ／ファイル名判定に縮退しました（ffmpeg 未検出）",
     "태그/파일명 판정으로 축소되었습니다(ffmpeg 없음)",
     "Сравнение только по тегам и именам (ffmpeg не найден)",
     "Réduit aux tags et noms de fichiers (ffmpeg introuvable)",
     "Auf Tags/Dateinamen reduziert (ffmpeg nicht gefunden)"),
    ("dedup_no_player", "播放通道未就绪，无法试听", "播放通道未就緒，無法試聽",
     "The player is not ready, cannot preview", "プレイヤーが未準備のため試聴できません",
     "플레이어가 준비되지 않아 미리들을 수 없습니다",
     "Плеер не готов, прослушивание недоступно",
     "Lecteur non prêt, écoute impossible", "Player nicht bereit, Vorschau nicht möglich"),
    ("dedup_nothing_selected", "没有勾选任何要处理的文件", "沒有勾選任何要處理的檔案",
     "No files selected for processing", "処理対象が選択されていません",
     "처리할 파일이 선택되지 않았습니다", "Не выбрано ни одного файла",
     "Aucun fichier sélectionné", "Keine Dateien ausgewählt"),
    ("dedup_groups", "分组列表", "分組清單", "Groups", "グループ一覧",
     "그룹 목록", "Группы", "Groupes", "Gruppen"),
    ("dedup_col_group", "组 / 档位", "組 / 檔位", "Group / tier", "グループ / 種別",
     "그룹 / 등급", "Группа / класс", "Groupe / niveau", "Gruppe / Stufe"),
    ("dedup_col_reclaim", "可释放", "可釋放", "Reclaimable", "解放可能", "확보 가능",
     "Освобождается", "Récupérable", "Freigebbar"),
    ("dedup_col_process", "处理", "處理", "Process", "処理", "처리", "Обработать",
     "Traiter", "Verarbeiten"),
    ("dedup_col_keep", "保留", "保留", "Keep", "保持", "유지", "Оставить", "Garder", "Behalten"),
    ("dedup_col_name", "文件名", "檔名", "File name", "ファイル名", "파일명",
     "Имя файла", "Nom du fichier", "Dateiname"),
    ("dedup_col_tier", "档位", "檔位", "Tier", "種別", "등급", "Класс", "Niveau", "Stufe"),
    ("dedup_col_evidence", "判定依据", "判定依據", "Evidence", "判定根拠", "판정 근거",
     "Обоснование", "Justification", "Begründung"),
    ("dedup_col_conf", "置信度", "可信度", "Conf.", "信頼度", "신뢰도", "Достоверн.",
     "Confiance", "Konfidenz"),
    ("dedup_col_format", "格式", "格式", "Format", "形式", "형식", "Формат", "Format", "Format"),
    ("dedup_col_spec", "规格", "規格", "Spec", "スペック", "규격", "Характеристики",
     "Spécifications", "Spezifikation"),
    ("dedup_col_size", "大小", "大小", "Size", "サイズ", "크기", "Размер", "Taille", "Größe"),
    ("dedup_col_duration", "时长", "時長", "Length", "長さ", "길이", "Длительность",
     "Durée", "Länge"),
    ("dedup_col_tags", "标签完整度", "標籤完整度", "Tag fill", "タグ充実度", "태그 충실도",
     "Заполненность тегов", "Remplissage des tags", "Tag-Füllstand"),
    ("dedup_col_path", "路径", "路徑", "Folder", "フォルダー", "폴더", "Папка",
     "Dossier", "Ordner"),
    ("dedup_col_mtime", "修改时间", "修改時間", "Modified", "更新日時", "수정 시각",
     "Изменён", "Modifié", "Geändert"),
    # ---- 设置面板 ----
    ("dedup_settings_title", "一键去重", "一鍵去重", "Find duplicates", "重複検出",
     "중복 찾기", "Поиск дубликатов", "Trouver les doublons", "Duplikate finden"),
    ("dedup_settings_hint", "三档预设，普通用户不必关心具体数字", "三檔預設，一般使用者不必在意具體數字",
     "Three presets; no need to tune raw numbers", "3 段階プリセット。数値を気にする必要はありません",
     "세 가지 프리셋. 숫자를 직접 만질 필요는 없습니다",
     "Три пресета — вникать в числа не нужно",
     "Trois préréglages ; inutile de régler les nombres",
     "Drei Voreinstellungen; Zahlen müssen Sie nicht kennen"),
    ("dedup_preset", "相似度阈值", "相似度閾值", "Similarity threshold", "類似度しきい値",
     "유사도 임계값", "Порог схожести", "Seuil de similarité", "Ähnlichkeitsschwelle"),
    ("dedup_preset_loose", "宽松（更多候选，需人工复核）", "寬鬆（更多候選，需人工複核）",
     "Loose (more candidates, review them)", "緩め（候補が多いので要確認）",
     "느슨함(후보가 많아 직접 확인 필요)", "Мягкий (больше кандидатов, проверяйте)",
     "Souple (plus de candidats, à vérifier)", "Locker (mehr Kandidaten, prüfen)"),
    ("dedup_preset_standard", "标准（推荐）", "標準（建議）", "Standard (recommended)",
     "標準（推奨）", "표준(권장)", "Стандартный (рекомендуется)", "Standard (recommandé)",
     "Standard (empfohlen)"),
    ("dedup_preset_strict", "严格（只报几乎确定的）", "嚴格（只報幾乎確定的）",
     "Strict (near-certain only)", "厳格（ほぼ確実なもののみ）",
     "엄격(거의 확실한 것만)", "Строгий (почти наверняка)",
     "Strict (quasi certain)", "Streng (fast sicher)"),
    ("dedup_keep_rule", "保留策略", "保留策略", "Keep policy", "保持ポリシー",
     "유지 정책", "Политика сохранения", "Politique de conservation", "Behalten-Strategie"),
    ("dedup_rule_quality", "音质优先（无损 → 高规格 → 高码率）",
     "音質優先（無損 → 高規格 → 高碼率）",
     "Quality first (lossless → higher spec → higher bitrate)",
     "音質優先（ロスレス → 高スペック → 高ビットレート）",
     "음질 우선(무손실 → 고규격 → 고비트레이트)",
     "Сначала качество (lossless → выше спец. → выше битрейт)",
     "Qualité d’abord (lossless → spec. → débit)",
     "Qualität zuerst (lossless → höhere Spez. → höhere Bitrate)"),
    ("dedup_rule_space", "空间优先（优先保留体积小的）", "空間優先（優先保留體積小的）",
     "Space first (keep the smaller file)", "容量優先（小さいファイルを残す）",
     "공간 우선(작은 파일 유지)", "Сначала место (оставить файл меньше)",
     "Espace d’abord (garder le plus petit)", "Speicher zuerst (kleinere Datei behalten)"),
    ("dedup_rule_path", "路径优先（优先保留目录更浅的）", "路徑優先（優先保留目錄較淺的）",
     "Path first (keep the shallower folder)", "パス優先（浅い階層を残す）",
     "경로 우선(얕은 폴더 유지)", "Сначала путь (оставить более короткий)",
     "Chemin d’abord (garder le plus court)", "Pfad zuerst (flachere Ebene behalten)"),
    ("dedup_cross_format", "跨格式比较（FLAC 与由它转出的 MP3 视为同源）",
     "跨格式比較（FLAC 與由它轉出的 MP3 視為同源）",
     "Compare across formats (FLAC and its MP3 are the same recording)",
     "形式をまたいで比較（FLAC とそこから作った MP3 を同一音源とみなす）",
     "형식 간 비교(FLAC과 변환 MP3를 같은 음원으로 봄)",
     "Сравнивать разные форматы (FLAC и его MP3 — один исходник)",
     "Comparer les formats (FLAC et son MP3 = même enregistrement)",
     "Formate vergleichen (FLAC und dessen MP3 = gleiche Aufnahme)"),
    ("dedup_include_suspect", "显示「疑似副本」（文件名相近，误报较多）",
     "顯示「疑似副本」（檔名相近，誤報較多）",
     "Show likely copies (similar file names, more false positives)",
     "「コピーの疑い」を表示（ファイル名が近いだけ。誤検出多め）",
     "‘복사본 의심’ 표시(파일명이 비슷할 뿐, 오탐 많음)",
     "Показывать «вероятные копии» (похожие имена, больше ложных срабатываний)",
     "Afficher les copies probables (noms proches, plus de faux positifs)",
     "„Wahrscheinliche Kopien“ zeigen (ähnliche Namen, mehr Fehlalarme)"),
    ("dedup_segments", "采样段数", "取樣段數", "Sample segments", "サンプル区間数",
     "샘플 구간 수", "Сегментов выборки", "Segments d’échantillon", "Stichproben-Segmente"),
    ("dedup_seg_seconds", "每段秒数", "每段秒數", "Seconds per segment", "1 区間の秒数",
     "구간당 초", "Секунд на сегмент", "Secondes par segment", "Sekunden pro Segment"),
    # ---- 去重主流程的提示文案（原先硬编码在 main_window，切语言时不会跟着变）
    ("dedup_no_tracks", "曲库为空，请先添加音频文件或文件夹。", "曲庫為空，請先加入音訊檔案或資料夾。",
     "The library is empty. Add audio files or folders first.",
     "ライブラリが空です。先に音声ファイルかフォルダを追加してください。",
     "라이브러리가 비어 있습니다. 먼저 오디오 파일이나 폴더를 추가하세요.",
     "Библиотека пуста. Сначала добавьте аудиофайлы или папки.",
     "Bibliothèque vide. Ajoutez d’abord des fichiers ou dossiers audio.",
     "Bibliothek ist leer. Zuerst Audiodateien oder Ordner hinzufügen."),
    ("dedup_busy", "{tasks} 仍在运行，请等它结束再进行去重扫描。",
     "{tasks} 仍在執行，請等它結束再進行去重掃描。",
     "{tasks} is still running. Wait for it to finish before scanning for duplicates.",
     "{tasks} が実行中です。終わってから重複スキャンを開始してください。",
     "{tasks} 실행 중입니다. 끝난 뒤 중복 검사를 시작하세요.",
     "{tasks} ещё выполняется. Дождитесь завершения, затем запустите поиск дубликатов.",
     "{tasks} est en cours. Attendez la fin avant de lancer l’analyse.",
     "{tasks} läuft noch. Erst danach nach Duplikaten suchen."),
    ("dedup_scan_started", "开始去重扫描：{count} 条曲目{degraded}",
     "開始去重掃描：{count} 條曲目{degraded}",
     "Duplicate scan started: {count} tracks{degraded}",
     "重複スキャン開始：{count} 曲{degraded}",
     "중복 검사 시작: {count}곡{degraded}",
     "Поиск дубликатов начат: {count} треков{degraded}",
     "Analyse des doublons lancée : {count} pistes{degraded}",
     "Duplikat-Scan gestartet: {count} Titel{degraded}"),
    ("dedup_scan_started_degraded", "（未找到 ffmpeg，仅按标签/文件名判定）",
     "（找不到 ffmpeg，僅依標籤/檔名判定）",
     " (ffmpeg not found, tags/file names only)",
     "（ffmpeg 未検出、タグ／ファイル名のみ）",
     " (ffmpeg 없음, 태그/파일명만)",
     " (ffmpeg не найден, только теги и имена)",
     " (ffmpeg introuvable, tags et noms seulement)",
     " (ffmpeg nicht gefunden, nur Tags und Namen)"),
    ("dedup_scan_done", "去重扫描完成：{count} 组，{scanned} 个比较对象，耗时 {elapsed}",
     "去重掃描完成：{count} 組，{scanned} 個比較物件，耗時 {elapsed}",
     "Scan finished: {count} groups, {scanned} items compared, {elapsed}",
     "スキャン完了：{count} グループ、比較 {scanned} 件、所要 {elapsed}",
     "검사 완료: {count}개 그룹, 비교 {scanned}건, 소요 {elapsed}",
     "Сканирование завершено: групп {count}, сравнено {scanned}, за {elapsed}",
     "Analyse terminée : {count} groupes, {scanned} éléments comparés, {elapsed}",
     "Scan fertig: {count} Gruppen, {scanned} verglichen, {elapsed}"),
    ("dedup_none_found", "没有发现重复文件。", "沒有發現重複檔案。",
     "No duplicates found.", "重複ファイルは見つかりませんでした。",
     "중복 파일을 찾지 못했습니다.", "Дубликаты не найдены.",
     "Aucun doublon trouvé.", "Keine Duplikate gefunden."),
    ("dedup_zero_groups", "{name}：0 组", "{name}：0 組", "{name}: 0 groups",
     "{name}：0 グループ", "{name}: 0개 그룹", "{name}: групп 0",
     "{name} : 0 groupe", "{name}: 0 Gruppen"),
    ("dedup_failed", "去重扫描失败：{message}", "去重掃描失敗：{message}",
     "Duplicate scan failed: {message}", "重複スキャン失敗：{message}",
     "중복 검사 실패: {message}", "Ошибка поиска дубликатов: {message}",
     "Échec de l’analyse des doublons : {message}", "Duplikat-Scan fehlgeschlagen: {message}"),
    ("dedup_summary_saved", "清单已保存：{path}", "清單已儲存：{path}", "List saved: {path}",
     "リストを保存しました：{path}", "목록 저장됨: {path}", "Список сохранён: {path}",
     "Liste enregistrée : {path}", "Liste gespeichert: {path}"),
    ("dedup_summary_label", "清单：{path}", "清單：{path}", "List: {path}", "リスト：{path}",
     "목록: {path}", "Список: {path}", "Liste : {path}", "Liste: {path}"),
    ("dedup_busy_title", "请稍候", "請稍候", "Please wait", "しばらくお待ちください",
     "잠시만 기다려 주세요", "Подождите", "Veuillez patienter", "Bitte warten"),
    ("dedup_no_tracks_title", "没有曲目", "沒有曲目", "No tracks", "曲がありません",
     "곡 없음", "Нет треков", "Aucune piste", "Keine Titel"),
    ("dedup_stop_playing", "检测到待清理文件正在播放，已先停止播放",
     "偵測到待清理檔案正在播放，已先停止播放",
     "A file to be cleaned was playing; playback stopped first.",
     "整理対象のファイルを再生中だったため、先に停止しました。",
     "정리할 파일이 재생 중이어서 먼저 재생을 멈췄습니다.",
     "Файл на очистку воспроизводился — воспроизведение остановлено.",
     "Un fichier à nettoyer était en lecture ; lecture arrêtée.",
     "Eine zu bereinigende Datei lief; Wiedergabe zuerst gestoppt."),
    ("dedup_deleted_count", "已彻底删除 {count} 个文件", "已徹底刪除 {count} 個檔案",
     "Permanently deleted {count} files", "{count} 件を完全削除しました",
     "{count}개 파일을 완전히 삭제했습니다", "Удалено безвозвратно: {count}",
     "{count} fichiers supprimés définitivement", "{count} Dateien endgültig gelöscht"),
    ("dedup_quarantined", "已隔离 {count} 个文件到 {path}，可在「隔离区管理」中还原",
     "已隔離 {count} 個檔案到 {path}，可在「隔離區管理」中還原",
     "Quarantined {count} files to {path}; restore them from Quarantine.",
     "{count} 件を {path} に隔離しました。「隔離領域」から復元できます。",
     "{count}개 파일을 {path}에 격리했습니다. 격리 구역에서 복원할 수 있습니다.",
     "Перемещено в карантин {count} файлов → {path}. Восстановить можно в «Карантине».",
     "{count} fichiers mis en quarantaine dans {path} ; restauration possible.",
     "{count} Dateien nach {path} verschoben; Wiederherstellung über Quarantäne."),
    ("dedup_recycled", "已移入回收站 {count} 个文件（可在资源管理器还原）",
     "已移入回收筒 {count} 個檔案（可在檔案總管還原）",
     "Moved {count} files to the Recycle Bin (restore from Explorer)",
     "{count} 件をごみ箱へ移動しました（エクスプローラーで復元可能）",
     "{count}개 파일을 휴지통으로 이동했습니다(탐색기에서 복원 가능)",
     "Перемещено в корзину: {count} (восстановление через Проводник)",
     "{count} fichiers déplacés à la corbeille (restauration via l’Explorateur)",
     "{count} Dateien in den Papierkorb verschoben (über Explorer wiederherstellbar)"),
    ("dedup_recycle_unavailable", "回收站不可用（{error}），改用隔离区",
     "回收筒不可用（{error}），改用隔離區",
     "Recycle Bin unavailable ({error}); using quarantine instead",
     "ごみ箱が使えません（{error}）。隔離領域を使用します",
     "휴지통을 사용할 수 없습니다({error}). 격리 구역을 사용합니다",
     "Корзина недоступна ({error}); используется карантин",
     "Corbeille indisponible ({error}) ; quarantaine utilisée",
     "Papierkorb nicht verfügbar ({error}); Quarantäne wird genutzt"),
    ("dedup_quarantined_fallback", "已隔离 {count} 个文件（可还原）",
     "已隔離 {count} 個檔案（可還原）", "Quarantined {count} files (restorable)",
     "{count} 件を隔離しました（復元可能）", "{count}개 파일 격리됨(복원 가능)",
     "Перемещено в карантин: {count} (восстановимо)",
     "{count} fichiers en quarantaine (restaurables)",
     "{count} Dateien in Quarantäne (wiederherstellbar)"),
    ("dedup_export_failed", "导出清单失败：{message}", "匯出清單失敗：{message}",
     "Failed to export the list: {message}", "リストの書き出しに失敗：{message}",
     "목록 내보내기 실패: {message}", "Не удалось экспортировать список: {message}",
     "Échec de l’export de la liste : {message}", "Liste exportieren fehlgeschlagen: {message}"),
    ("dedup_open_list_failed", "打开清单失败：{message}", "開啟清單失敗：{message}",
     "Failed to open the list: {message}", "リストを開けません：{message}",
     "목록 열기 실패: {message}", "Не удалось открыть список: {message}",
     "Échec de l’ouverture de la liste : {message}", "Liste öffnen fehlgeschlagen: {message}"),
    # ---- 选择校验错误（core 返回中文，UI 逐条本地化：core 不该知道界面语言）
    ("dedup_err_keep_one", "第 {gid} 组必须至少保留一个文件", "第 {gid} 組必須至少保留一個檔案",
     "Group {gid} must keep at least one file", "グループ {gid} は最低 1 ファイル残してください",
     "{gid}번 그룹은 최소 1개 파일을 남겨야 합니다",
     "В группе {gid} должен остаться хотя бы один файл",
     "Le groupe {gid} doit conserver au moins un fichier",
     "Gruppe {gid} muss mindestens eine Datei behalten"),
    ("dedup_err_no_keeper", "第 {gid} 组没有指定保留项", "第 {gid} 組沒有指定保留項",
     "Group {gid} has no keeper", "グループ {gid} に保持対象がありません",
     "{gid}번 그룹에 유지 항목이 없습니다", "В группе {gid} не выбран основной файл",
     "Aucun fichier conservé pour le groupe {gid}",
     "Gruppe {gid} hat keine Datei zum Behalten"),
    ("dedup_err_keeper_selected", "第 {gid} 组的保留项不能被处理", "第 {gid} 組的保留項不能被處理",
     "The keeper of group {gid} cannot be processed",
     "グループ {gid} の保持対象は処理できません",
     "{gid}번 그룹의 유지 항목은 처리할 수 없습니다",
     "Основной файл группы {gid} нельзя обрабатывать",
     "Le fichier conservé du groupe {gid} ne peut pas être traité",
     "Die Datei zum Behalten in Gruppe {gid} darf nicht verarbeitet werden"),
    ("dedup_err_duplicate_entry", "第 {gid} 组存在同一文件的重复条目",
     "第 {gid} 組存在同一檔案的重复條目",
     "Group {gid} contains the same file twice", "グループ {gid} に同じファイルが重複しています",
     "{gid}번 그룹에 같은 파일이 중복되어 있습니다",
     "В группе {gid} один и тот же файл встречается дважды",
     "Le groupe {gid} contient deux fois le même fichier",
     "Gruppe {gid} enthält dieselbe Datei doppelt"),
)

for _row in _DEDUP_ROWS:
    _TRANSLATIONS[_row[0]] = dict(zip(LOCALE_NAMES, _row[1:]))


# ---------------------------------------------------------------- 任务续跑（v1.9 P0-3）
# 为什么这一组用元组登记而不是直接写进 _TRANSLATIONS 字典：8 种语言 × 5 条
# 手写字典字面量很容易漏一种，而漏了不会报错 —— 运行时静默回落到简体中文，
# 只有对应语言的用户才会发现。元组 + zip(LOCALE_NAMES) 强制每条都写满 8 格，
# 少写一格就是 ValueError/错位，写的时候就炸，不留给运行时。
_TASK_ROWS = (
    # 标题不用「恢复任务」而用「未完成的任务」：后者是状态描述，用户看到就明白
    # 发生了什么；前者像功能名，反倒要多想一步。
    ("task_resume_title",
     "未完成的任务", "未完成的任務", "Unfinished task", "未完了のタスク",
     "미완료 작업", "Незавершённая задача", "Tâche inachevée",
     "Unvollständige Aufgabe"),
    # 文案里点明「文件数」而不是「任务数」：用户感知的是歌/文件，不是任务这个抽象体
    ("task_resume_text",
     "上次有 {n} 个文件未处理完，是否继续？", "上次有 {n} 個檔案未處理完，是否繼續？",
     "{n} files from the last run were not finished. Continue?",
     "前回 {n} 個のファイルが未処理です。続行しますか？",
     "지난번에 {n}개 파일이 남았습니다. 계속할까요?",
     "С прошлого запуска осталось файлов: {n}. Продолжить?",
     "{n} fichiers n’ont pas été traités lors de la dernière exécution. Continuer ?",
     "Beim letzten Lauf blieben {n} Dateien offen. Fortsetzen?"),
    ("task_resume_continue", "继续", "繼續", "Continue", "続行", "계속",
     "Продолжить", "Continuer", "Fortsetzen"),
    ("task_resume_later", "稍后", "稍後", "Later", "あとで", "나중에",
     "Позже", "Plus tard", "Später"),
    # 这条文案承担解释职责：用户点「继续」却什么都没跑时必须知道原因，
    # 否则会以为功能坏了。「已改动或已删除」直接对应 stale 的两个来源。
    ("task_resume_empty",
     "没有可继续处理的文件（源文件已改动或已删除）",
     "沒有可繼續處理的檔案（原始檔案已變更或刪除）",
     "Nothing to resume — the source files have changed or been deleted",
     "続行できるファイルがありません（元ファイルが変更または削除されています）",
     "계속할 파일이 없습니다(원본이 변경되었거나 삭제됨)",
     "Нечего продолжать — исходные файлы изменены или удалены",
     "Rien à reprendre — les fichiers sources ont été modifiés ou supprimés",
     "Nichts fortzusetzen — die Quelldateien wurden geändert oder gelöscht"),
)

for _row in _TASK_ROWS:
    _TRANSLATIONS[_row[0]] = dict(zip(LOCALE_NAMES, _row[1:]))


# ---------------------------------------------------------------- 指纹查重配置（v1.9 P0-4）
# 这一组全部围绕「启用 D0 档」的前置条件：工具、凭据、以及缺任何一个时给用户
# 的下一步动作。文案必须指明「去哪做什么」，只说「不可用」等于把问题丢回给用户。
_ACOUSTID_ROWS = (
    ("dedup_include_acoustid",
     "按指纹判定同一录音（D0）", "依指紋判定同一錄音（D0）",
     "Match the same recording by fingerprint (D0)", "指紋で同一録音を判定（D0）",
     "지문으로 동일 녹음 판정(D0)", "Определять тот же трек по отпечатку (D0)",
     "Identifier le même enregistrement par empreinte (D0)",
     "Gleiche Aufnahme per Fingerprint erkennen (D0)"),
    # 缺工具时给出**具体路径**而不是「请安装依赖」：用户不可能猜到我们要
    # data/tools/ 这个约定，也不会知道要重启才生效。
    ("dedup_acoustid_unavailable",
     "需要 fpcalc 工具。请把 fpcalc.exe 放到程序目录的 data/tools/ 下后重启。",
     "需要 fpcalc 工具。請把 fpcalc.exe 放到程式目錄的 data/tools/ 下後重新啟動。",
     "The fpcalc tool is required. Put fpcalc.exe into data/tools/ under the"
     " program folder, then restart.",
     "fpcalc ツールが必要です。fpcalc.exe をプログラムフォルダーの data/tools/ に"
     "置いて再起動してください。",
     "fpcalc 도구가 필요합니다. fpcalc.exe를 프로그램 폴더의 data/tools/에 넣고"
     " 다시 시작하세요.",
     "Требуется утилита fpcalc. Поместите fpcalc.exe в data/tools/ каталога"
     " программы и перезапустите.",
     "L’outil fpcalc est requis. Placez fpcalc.exe dans data/tools/ du dossier du"
     " programme, puis redémarrez.",
     "Das Tool fpcalc wird benötigt. Legen Sie fpcalc.exe in data/tools/ im"
     " Programmordner ab und starten Sie neu."),
    ("dedup_acoustid_no_key",
     "需在设置中填入 AcoustID API Key", "需在設定中填入 AcoustID API Key",
     "Fill in an AcoustID API key in Settings", "設定で AcoustID API キーを入力してください",
     "설정에서 AcoustID API 키를 입력하세요", "Укажите ключ AcoustID API в настройках",
     "Saisissez une clé API AcoustID dans les paramètres",
     "AcoustID-API-Schlüssel in den Einstellungen eintragen"),
    # 产品名不翻译：八种语言都写 AcoustID API Key，用户搜官方文档时能对上。
    ("acoustid_key_label", "AcoustID API Key", "AcoustID API Key",
     "AcoustID API Key", "AcoustID API Key", "AcoustID API Key",
     "AcoustID API Key", "AcoustID API Key", "AcoustID API Key"),
    ("acoustid_key_hint",
     "免费申请：https://acoustid.org/login （填入后可启用查重 D0 档）",
     "免費申請：https://acoustid.org/login （填入後可啟用查重 D0 檔）",
     "Free key: https://acoustid.org/login (enables the D0 dedup tier)",
     "無料取得：https://acoustid.org/login （入力すると重複チェックの D0 を有効化）",
     "무료 발급: https://acoustid.org/login (입력하면 중복 검사 D0 사용 가능)",
     "Бесплатный ключ: https://acoustid.org/login (включает уровень D0 при"
     " поиске дубликатов)",
     "Clé gratuite : https://acoustid.org/login (active le niveau D0 de la"
     " déduplication)",
     "Kostenloser Schlüssel: https://acoustid.org/login (aktiviert die D0-Stufe"
     " der Dublettenprüfung)"),
)

for _row in _ACOUSTID_ROWS:
    _TRANSLATIONS[_row[0]] = dict(zip(LOCALE_NAMES, _row[1:]))


# ---------------------------------------------------------------- 数据源优先级（v1.9 P1-1）
# 源键（netmusic/qqmusic/...）不翻译，翻译的是展示名；两者分开才能既保证配置
# 稳定又能随时改文案。专有名词在多数语言里保持原名 —— 用户搜官方文档时需要
# 看到能对上的词，硬译成"音乐大脑"之类只会让人找不到北。
_SOURCE_ROWS = (
    ("source_page_title", "数据源", "資料來源", "Sources", "データソース",
     "데이터 소스", "Источники", "Sources", "Quellen"),
    ("source_group_metadata", "元数据", "中繼資料", "Metadata", "メタデータ",
     "메타데이터", "Метаданные", "Métadonnées", "Metadaten"),
    ("source_group_lyrics", "歌词", "歌詞", "Lyrics", "歌詞",
     "가사", "Тексты песен", "Paroles", "Songtexte"),
    ("source_group_cover", "封面", "封面", "Cover art", "カバーアート",
     "커버 아트", "Обложки", "Pochettes", "Cover"),
    ("source_netmusic", "网易云音乐", "網易雲音樂", "NetEase Cloud Music",
     "NetEase Cloud Music", "NetEase Cloud Music", "NetEase Cloud Music",
     "NetEase Cloud Music", "NetEase Cloud Music"),
    ("source_qqmusic", "QQ 音乐", "QQ 音樂", "QQ Music", "QQ 音楽",
     "QQ 뮤직", "QQ Music", "QQ Music", "QQ Music"),
    ("source_musicbrainz", "MusicBrainz", "MusicBrainz", "MusicBrainz",
     "MusicBrainz", "MusicBrainz", "MusicBrainz", "MusicBrainz", "MusicBrainz"),
    ("source_itunes", "iTunes", "iTunes", "iTunes", "iTunes",
     "iTunes", "iTunes", "iTunes", "iTunes"),
    ("source_lrclib", "LRCLIB", "LRCLIB", "LRCLIB", "LRCLIB",
     "LRCLIB", "LRCLIB", "LRCLIB", "LRCLIB"),
    ("source_coverart", "Cover Art Archive", "Cover Art Archive",
     "Cover Art Archive", "Cover Art Archive", "Cover Art Archive",
     "Cover Art Archive", "Cover Art Archive", "Cover Art Archive"),
    ("source_candidate", "匹配结果自带图片", "比對結果自帶圖片",
     "Image from the match", "マッチ結果の画像", "매치 결과의 이미지",
     "Изображение из результата", "Image du résultat",
     "Bild aus dem Treffer"),
    ("source_move_up", "上移", "上移", "Move up", "上へ",
     "위로", "Вверх", "Monter", "Nach oben"),
    ("source_move_down", "下移", "下移", "Move down", "下へ",
     "아래로", "Вниз", "Descendre", "Nach unten"),
    # 这句承担解释职责：用户会担心「取消勾选是不是就再也用不了这个源」，
    # 必须明确说清禁用只作用于自动接力。
    ("source_disabled_hint",
     "取消勾选可禁用该源：禁用后不参与自动接力，手动「重新匹配」时仍可选择。",
     "取消勾選可停用該來源：停用後不參與自動接力，手動「重新比對」時仍可選擇。",
     "Uncheck to disable a source: it is skipped in automatic fallback,"
     " but manual re-match can still use it.",
     "チェックを外すとそのソースを無効にできます。自動フォールバックでは使われませんが、"
     "手動の「再マッチング」では選択できます。",
     "체크를 해제하면 해당 소스를 사용하지 않습니다. 자동 대체에서는 제외되지만"
     " 수동 '다시 매칭'에서는 선택할 수 있습니다.",
     "Снимите флажок, чтобы отключить источник: он не участвует в автоматическом"
     " переборе, но доступен при ручном «Сопоставить заново».",
     "Décochez pour désactiver une source : elle est ignorée lors du basculement"
     " automatique, mais reste disponible via « Relancer la correspondance ».",
     "Abwählen deaktiviert eine Quelle: sie wird beim automatischen Wechsel"
     " übersprungen, bleibt aber bei manueller Neuzuordnung wählbar."),
)

for _row in _SOURCE_ROWS:
    _TRANSLATIONS[_row[0]] = dict(zip(LOCALE_NAMES, _row[1:]))



# ---------------------------------------------------------------- 接口


def set_locale(locale: str) -> None:
    """切换当前语言；非法语言码静默忽略。

    不抛异常也不回落：调用方（菜单、设置、命令行）各自可能传入未知值，
    静默保留上一个有效语言比让启动流程崩掉更合适。
    """
    global _current
    if locale in LOCALE_NAMES:
        _current = locale


def current() -> str:
    """当前语言码（如 ``zh_CN`` / ``en``）。"""
    return _current


def locale_names() -> dict[str, str]:
    """语言码 → 显示名的副本。

    返回副本而不是原字典：调用方（菜单构建）会遍历它，直接给内部字典
    会让外部无意间的修改污染全局语言表。
    """
    return dict(LOCALE_NAMES)


def tr(key: str, **kwargs: str) -> str:
    """取当前语言译文；缺词条/缺语言时回退到简体中文。"""
    entry = _TRANSLATIONS.get(key)
    text = ""
    if entry:
        text = entry.get(_current) or entry.get("zh_CN") or key
    else:
        text = key
    if kwargs:
        try:
            text = text.format(**kwargs)
        except (KeyError, IndexError):
            pass
    return text


def tr_verdict(verdict: str) -> str:
    """把判定结论映射到当前语言（不影响内部判断，只用于显示）。"""
    mapping = {
        "真无损": "verdict_true", "真 DSD": "verdict_dsd", "假无损": "verdict_fake",
        "疑似假无损": "verdict_suspect", "疑似升频": "verdict_upsampled",
        "疑似升位深": "verdict_upscaled", "疑似假 DSD": "verdict_fake_dsd",
        "无法判定": "verdict_unknown",
    }
    key = mapping.get(verdict)
    return tr(key) if key else verdict


def tr_theme(name: str) -> str:
    """主题名 → 当前语言译文（键形如 ``theme:dark``）。

    主题名是英文标识（dark / light / glass…），翻译表里用前缀区分，
    避免与普通词条重名。
    """
    return tr(f"theme:{name}")


#: 重命名模板里的变量名（只影响显示，写入设置时仍用中文变量）
_RENAME_VARS = {
    "歌手": {"zh_TW": "歌手", "en": "artist", "ja": "アーティスト", "ko": "아티스트",
             "ru": "исполнитель", "fr": "artiste", "de": "Künstler"},
    "歌名": {"zh_TW": "歌名", "en": "title", "ja": "曲名", "ko": "곡명",
             "ru": "название", "fr": "titre", "de": "Titel"},
    "专辑": {"zh_TW": "專輯", "en": "album", "ja": "アルバム", "ko": "앨범",
             "ru": "альбом", "fr": "album", "de": "Album"},
    "年份": {"zh_TW": "年份", "en": "year", "ja": "年", "ko": "연도",
             "ru": "год", "fr": "année", "de": "Jahr"},
    "流派": {"zh_TW": "流派", "en": "genre", "ja": "ジャンル", "ko": "장르",
             "ru": "жанр", "fr": "genre", "de": "Genre"},
    "曲目": {"zh_TW": "曲目", "en": "track", "ja": "曲番号", "ko": "트랙",
             "ru": "трек", "fr": "piste", "de": "Titelnummer"},
    "碟号": {"zh_TW": "碟號", "en": "disc", "ja": "ディスク", "ko": "디스크",
             "ru": "диск", "fr": "disque", "de": "Disc"},
    "格式": {"zh_TW": "格式", "en": "format", "ja": "形式", "ko": "형식",
             "ru": "формат", "fr": "format", "de": "Format"},
}


def tr_template(text: str) -> str:
    """翻译重命名模板里的中文变量名（只用于展示）。"""
    if not text or _current == "zh_CN":
        return text
    for source, names in _RENAME_VARS.items():
        localized = names.get(_current)
        if localized:
            text = text.replace("{" + source, "{" + localized)
    return text


# ---------------------------------------------------------------- 全界面文本
#
# 键是简体中文原文，值是各语言译文。用原文当键的好处是：老代码里的
# `QLabel("曲目详情")` 不需要逐个改写成 key，`localize_tree()` 能直接
# 把控件树里的文案替换掉；新增文案也只要在这里补一行。

from .ui_text import TITLE_PREFIXES as _TITLE_PREFIXES
from .ui_text import UI_TEXT as _UI_TEXT
from .ui_text_html import (
    ABOUT_INTRO as _HTML_ABOUT,
    DISCLAIMER_TEXT as _HTML_DISCLAIMER,
    LICENSE_SUMMARY as _HTML_LICENSE,
    NOTICE as _HTML_NOTICE,
    THIRD_PARTY_INTRO as _HTML_THIRD_INTRO,
    THIRD_PARTY_NOTE as _HTML_THIRD_NOTE,
    THIRD_PARTY_PURPOSE as _HTML_PURPOSE,
)

_HTML_BLOCKS = {
    "about_intro": _HTML_ABOUT,
    "disclaimer": _HTML_DISCLAIMER,
    "license_summary": _HTML_LICENSE,
    "notice": _HTML_NOTICE,
    "third_party_intro": _HTML_THIRD_INTRO,
    "third_party_note": _HTML_THIRD_NOTE,
}


def tr_html(key: str, **kwargs) -> str:
    """取整段富文本（关于页/使用须知）并按主题色等占位符填充。"""
    entry = _HTML_BLOCKS.get(key, {})
    text = entry.get(_current) or entry.get("en") or entry.get("zh_CN") or ""
    try:
        return text.format(**kwargs)
    except (KeyError, IndexError, ValueError):
        return text


def tr_purpose(text: str) -> str:
    """第三方组件列表里的用途说明。"""
    entry = _HTML_PURPOSE.get(text)
    if entry is None:
        return tr_text(text)
    return entry.get(_current) or entry.get("en") or text


_SOURCE_CACHE: dict[str, str] | None = None
_TEMPLATE_CACHE: dict[str | None, list[tuple[re.Pattern, str]]] | None = None

#: 匹配 {name} 占位符（含格式说明符 {name:02d}）
_PLACEHOLDER = re.compile(r"\{([^{}:]+)(?::([^{}]+))?\}")


def _compile_template(text: str) -> re.Pattern | None:
    """把「固定文案 + {占位符}」编译成可匹配已填充文案的正则。"""
    parts: list[str] = []
    names: list[str] = []
    last = 0
    for match in _PLACEHOLDER.finditer(text):
        name = match.group(1).strip()
        # 带格式说明符的多是「变量示例」文案，不参与动态匹配
        if match.group(2) or not name.isidentifier() or name in names:
            return None
        names.append(name)
        parts.append(re.escape(text[last:match.start()]))
        parts.append(f"(?P<{name}>.+?)")
        last = match.end()
    parts.append(re.escape(text[last:]))
    return re.compile("^" + "".join(parts) + "$", re.DOTALL)


def _template_index() -> dict[str | None, list[tuple[re.Pattern, str]]]:
    """所有含占位符词条（8 语言版本）-> 对应简体中文原文。

    只收「固定文案里有实词」的模板：像 ``{歌手} - {歌名}`` 这种纯变量拼接
    是重命名示例，不应参与动态匹配，否则会把用户歌名当成界面文案。
    按首字符分桶，表格里成千上万条用户数据不必逐条跑全部正则。
    """
    global _TEMPLATE_CACHE
    if _TEMPLATE_CACHE is not None:
        return _TEMPLATE_CACHE

    candidates: list[tuple[int, re.Pattern, str, str | None]] = []
    seen: set[str] = set()
    for source, entry in _UI_TEXT.items():
        if "{" not in source:
            continue
        for variant in entry.values():
            if "{" not in variant:
                continue
            literal = _PLACEHOLDER.sub("", variant)
            if not re.search(
                r"[A-Za-z\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]", literal
            ):
                continue
            pattern = _compile_template(variant)
            if pattern is None or pattern.pattern in seen:
                continue
            seen.add(pattern.pattern)
            first = None if variant.startswith("{") else variant[0]
            candidates.append((len(literal), pattern, source, first))

    # 固定文案越长越具体，先匹配，避免短模板抢走整句
    candidates.sort(key=lambda item: item[0], reverse=True)
    buckets: dict[str | None, list[tuple[re.Pattern, str]]] = {}
    for _, pattern, source, first in candidates:
        buckets.setdefault(first, []).append((pattern, source))
    _TEMPLATE_CACHE = buckets
    return _TEMPLATE_CACHE


def _match_template(text: str) -> tuple[str, dict[str, str]] | None:
    """把一段文本匹配到「中文模板 → 译文」的索引项。

    先按首字符查桶、再查 ``None`` 桶：绝大多数文案首字符不同，按首字符
    分桶能把几百条模板的线性扫描降到几次比较；``None`` 桶放那些无法确定
    首字符的模板（以变量开头），作兜底。

    返回 ``(源模板, 命名组)``：命名组用于把模板里的变量原样替换回译文。
    """
    index = _template_index()
    for bucket in (index.get(text[0]), index.get(None)):
        if not bucket:
            continue
        for pattern, source in bucket:
            match = pattern.match(text)
            if match:
                return source, match.groupdict()
    return None


def _source_map() -> dict[str, str]:
    """所有语言译文 -> 简体中文原文（首次调用后缓存）。"""
    global _SOURCE_CACHE
    if _SOURCE_CACHE is not None:
        return _SOURCE_CACHE
    mapping: dict[str, str] = {}
    for entry in _TRANSLATIONS.values():
        source = entry.get("zh_CN")
        if not source:
            continue
        for value in entry.values():
            mapping.setdefault(value, source)
    for source, entry in _UI_TEXT.items():
        for value in entry.values():
            mapping.setdefault(value, source)
    _SOURCE_CACHE = mapping
    return mapping


def tr_text(text: str) -> str:
    """按简体中文原文取当前语言译文；找不到时原样返回。"""
    if not text:
        return text
    source = _source_map().get(text, text)
    if _current == "zh_CN":
        return source
    entry = _UI_TEXT.get(source)
    if entry is not None:
        return entry.get(_current) or entry.get("en") or source
    for values in _TRANSLATIONS.values():
        if values.get("zh_CN") == source:
            return values.get(_current) or values.get("zh_CN") or source

    # 已经填充过数据的动态文案（如「共 4 首 · 无损 4 …」）
    matched = _match_template(text)
    if matched is not None:
        template, values = matched
        return tr_format(template, **values)
    return source


def tr_format(template: str, /, **kwargs) -> str:
    """翻译含占位符的文案；格式化失败时返回未格式化的译文。

    第一个参数声明为**仅位置参数**（``/``）：界面文案里的占位符正好有
    ``{source}``（歌词来源、封面来源）和 ``{template}``（重命名模板预览），
    调用方会写成 ``tr_format("模板：{template}", template=...)``。若形参可
    按关键字传入，就会和同名占位符撞成 ``got multiple values for argument``，
    整个对话框/状态栏渲染中断。改成定位参数后，``template=`` 只会进入
    ``kwargs``，不会再与形参冲突。
    """
    # 两种登记方式都要支持：v1.6 用「简体中文原文」当键（界面里直接写中文），
    # v1.7 起新词条用显式 key（`sig_l1_bypass_mixer` 这类，中文里带占位符的
    # 长句当 key 太脆）。先按键查，查不到再按原文查。
    text = tr(template) if template in _TRANSLATIONS else tr_text(template)
    try:
        return text.format(**kwargs)
    except (KeyError, IndexError, ValueError):
        return text


def tr_dynamic(text: str) -> str:
    """翻译带文件名的窗口标题等「固定前缀 + 用户数据」。"""
    if not text:
        return text
    exact = tr_text(text)
    if exact != text:
        return exact
    mapped = _source_map().get(text)
    if mapped is not None:
        return tr_text(mapped)
    for source, translations in _TITLE_PREFIXES:
        if text.startswith(source):
            translated = (
                translations.get(_current)
                or translations.get("en")
                or source
            )
            return translated + text[len(source):]
    return text


def install_localizer(app) -> None:
    """安装 Show 事件过滤器：对话框一显示就自动翻译其中的控件。"""
    if getattr(app, "_seqaudio_i18n_localizer", None) is not None:
        return
    from PySide6.QtCore import QEvent, QObject
    from PySide6.QtWidgets import QWidget

    class _Localizer(QObject):
        def eventFilter(self, obj, event):  # noqa: N802
            """自动翻译新弹出的窗口（Show 事件时做一次语言本地化）。

            靠这个过滤器而不是在每个对话框里手写 ``localize_tree``：新增对话框时
            很容易忘记加那行调用，而漏掉的后果是「主界面英文、弹窗中文」的混排。

            只处理 ``isWindow()`` 的顶层控件：子控件会在父窗口本地化时被一起处理，
            重复遍历纯属浪费。
            """
            if (
                event.type() == QEvent.Show
                and isinstance(obj, QWidget)
                and obj.isWindow()
            ):
                localize_tree(obj)
            return False

    localizer = _Localizer(app)
    app._seqaudio_i18n_localizer = localizer
    app.installEventFilter(localizer)


def localize_tree(root) -> None:
    """把一棵控件树里能识别的中文文案替换成当前语言。"""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import (
        QAbstractButton,
        QAbstractSpinBox,
        QComboBox,
        QDialogButtonBox,
        QGroupBox,
        QLabel,
        QLineEdit,
        QListWidget,
        QMenu,
        QMessageBox,
        QPlainTextEdit,
        QTabWidget,
        QTableWidget,
        QTextEdit,
        QWidget,
    )

    protected = set(LOCALE_NAMES.values())

    def translate(value: str) -> str:
        """翻译时保留首尾空白（胶囊标签用空格做内边距）。"""
        if not value or value in protected:
            return value
        if value.strip() in ("—", "-", ""):
            return value
        stripped = value.strip()
        translated = tr_text(stripped)
        if translated == stripped:
            return value
        left = value[: len(value) - len(value.lstrip())]
        right = value[len(value.rstrip()):]
        return left + translated + right

    def apply_text(obj, getter, setter) -> None:
        """读取控件文本、翻译、有变化才写回。

        ``except (AttributeError, RuntimeError)``：控件可能已经在 ``deleteLater``
        之后被销毁，此时 setter 抛 ``RuntimeError``（"wrapped C/C++ object has
        been deleted"）。翻译是尽力而为的遍历，不能因为一个死控件中断整棵树。
        """
        try:
            current = getter()
            translated = translate(current)
            if translated != current:
                setter(translated)
        except (AttributeError, RuntimeError):
            pass

    for widget in [root] + root.findChildren(QWidget):
        if not isinstance(widget, QWidget):
            continue
        title = widget.windowTitle()
        if title:
            translated_title = tr_dynamic(title)
            if translated_title != title:
                widget.setWindowTitle(translated_title)
        apply_text(widget, widget.toolTip, widget.setToolTip)
        if isinstance(widget, QAbstractButton):
            apply_text(widget, widget.text, widget.setText)
        if isinstance(widget, QLabel):
            apply_text(widget, widget.text, widget.setText)
        if isinstance(widget, QLineEdit):
            apply_text(widget, widget.placeholderText, widget.setPlaceholderText)
        if isinstance(widget, QPlainTextEdit):
            apply_text(widget, widget.placeholderText, widget.setPlaceholderText)
        if isinstance(widget, QTextEdit):
            apply_text(widget, widget.placeholderText, widget.setPlaceholderText)
        if isinstance(widget, QGroupBox):
            apply_text(widget, widget.title, widget.setTitle)
        if isinstance(widget, QAbstractSpinBox):
            apply_text(widget, widget.suffix, widget.setSuffix)
        if isinstance(widget, QComboBox):
            for index in range(widget.count()):
                current = widget.itemText(index)
                translated = translate(current)
                if translated != current:
                    widget.setItemText(index, translated)
                tip = widget.itemData(index, Qt.ToolTipRole)
                if isinstance(tip, str) and tip:
                    translated_tip = translate(tip)
                    if translated_tip != tip:
                        widget.setItemData(index, translated_tip, Qt.ToolTipRole)
        if isinstance(widget, QTabWidget):
            for index in range(widget.count()):
                current = widget.tabText(index)
                translated = translate(current)
                if translated != current:
                    widget.setTabText(index, translated)
        if isinstance(widget, QTableWidget):
            for index in range(widget.columnCount()):
                item = widget.horizontalHeaderItem(index)
                if item is not None:
                    current = item.text()
                    translated = translate(current)
                    if translated != current:
                        item.setText(translated)
        if isinstance(widget, QListWidget):
            for index in range(widget.count()):
                item = widget.item(index)
                if item is not None:
                    current = item.text()
                    translated = translate(current)
                    if translated != current:
                        item.setText(translated)
        if isinstance(widget, QMessageBox) or isinstance(widget, QDialogButtonBox):
            _localize_standard_buttons(widget)

    for menu in root.findChildren(QMenu):
        apply_text(menu, menu.title, menu.setTitle)
        for action in menu.actions():
            apply_text(action, action.text, action.setText)
            apply_text(action, action.toolTip, action.setToolTip)


def _localize_standard_buttons(container) -> None:
    """Qt 标准按钮的文字不随语言变化，按当前语言重设。"""
    from PySide6.QtWidgets import QMessageBox

    mapping = {
        QMessageBox.Ok: "msg_ok",
        QMessageBox.Cancel: "msg_cancel",
        QMessageBox.Yes: "msg_yes",
        QMessageBox.No: "msg_no",
        QMessageBox.Close: "msg_close",
        QMessageBox.Save: "msg_save",
        QMessageBox.Discard: "msg_discard",
        QMessageBox.Apply: "msg_apply",
        QMessageBox.Reset: "msg_reset",
    }
    for button in container.buttons():
        key = mapping.get(container.standardButton(button))
        if key is not None:
            button.setText(tr(key))

