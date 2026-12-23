# 配合 jq -n --stream 逐条还原数组元素，按文件名补齐数据划分。
fromstream(1 | truncate_stream(inputs))
| .split = (.split // (input_filename | split("/") | last | rtrimstr(".json")))
| [$kind, tojson] | @csv
