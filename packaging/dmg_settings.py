"""dmgbuild 配置：拖拽式安装窗口。

用法（build_mac.sh 里调用）：
    .buildenv/bin/python -m dmgbuild -s packaging/dmg_settings.py \
        -D app=/path/to/简谱助手.app "简谱助手" out.dmg

窗口尺寸 660x400 与 resources/dmg-background.png 一致：
左侧应用图标 (170, 200)、右侧「应用程序」快捷方式 (490, 200)。
"""

import os

app = defines["app"]
app_name = os.path.basename(app)
resources = os.path.join(defines.get("root", os.getcwd()), "resources")

filename = defines.get("filename", "简谱助手.dmg")
volume_name = "简谱助手"
format = "UDZO"
filesystem = "HFS+"

# 背景：640/660 宽的浅色图，带标题与箭头
background = os.path.join(resources, "dmg-background.png")

window_rect = ((240, 200), (660, 400))
icon_size = 120
text_size = 13

files = [app]
symlinks = {"应用程序": "/Applications"}
icon_locations = {
    app_name: (170, 200),
    "应用程序": (490, 200),
}

default_view = "icon-view"
show_status_bar = False
show_tab_view = False
show_path_bar = False
show_sidebar = False
arrange_by = None
label_pos = "bottom"
