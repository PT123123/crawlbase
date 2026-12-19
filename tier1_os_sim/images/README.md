# 模板图片目录

把「要在屏幕上找的东西」裁成 PNG 放在这里，第 1 档的 `locate` / `wait_for_image` / `click_image`
就会在这一目录里按文件名查找（查找顺序：绝对路径 → `image_dir` 参数 → 当前工作目录 → 本目录 → 产物目录）。

## 怎么裁才准

1. **只裁目标元素本身**，不要带周围背景。背景一变，匹配就废。
2. **带上明显特征**。纯色方块能用（会自动换 SQDIFF 匹配），但**有纹理、有边界、有文字**的模板得分高得多。
3. **尺寸适中**：一般是元素的原始像素尺寸。太大容易受缩放/滚动影响，太小（<8px）容易误匹配。
4. 如果同一元素在不同缩放下都要找，用多尺度搜索：

   ```bash
   python tier1_os_sim/cli.py --action click_image \
       --param image=submit_btn.png --param scales='[1.0,0.9,0.8,1.1,1.25]'
   ```

5. 拿不准裁得对不对，先只定位不点击：

   ```bash
   python tier1_os_sim/cli.py --action locate \
       --param image=submit_btn.png --param save_context=true --pretty
   ```

   `save_context=true` 会把当前屏幕存下来，方便对照。

## 命名建议

用「界面_元素」的写法，例如 `login_username_input.png`、`topbar_search_icon.png`。
这样脚本和其他人一眼能看出它属于哪个界面。

## 注意

本目录下的图片默认**不入版本库**（见 `.gitignore`）—— 界面截图里常常带账号名、余额、地址之类的信息。
只在需要共享给团队时才手动加白名单。
