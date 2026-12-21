# Ukraine Electricity Extra Outages
Parser of schedules for electricity outages within Ukraine.<br>
Created as addition to https://github.com/Svitlobot-official and cover regions which are missed within https://github.com/fastiuk/ukraine-energy-monitor/tree/main.
## Files
[data/index.json](https://github.com/ovasylenko-ctrl/ukraine-outages-extra/blob/main/data/index.json) - list of all endpoints with power outages data<br>
/data/region/X.X.json - endpoint for the respective 'X.X' group of power outages schedule within respective 'region'.
## Sources
[Kirovohrad region](https://t.me/s/SvitloKropyvnytskyiMisto) <br>
[Mykolaiv](https://off.energy.mk.ua/api/v2/schedule/active)<br>
[Sumy](https://www.soe.com.ua/press-service/news)<br>
[Volynska](https://api-voe-poweron.inneti.net/api/options?option_key%5B%5D=pw_gpv_image_today&option_key%5B%5D=pw_gpv_image_tomorrow)
## Independent scraper (`outages/`)
A scraper of its own, without the `ukraine-energy-monitor` library, following the same method: each region has its sources in order (main, then fallbacks), requests go only to the source's own hosts over HTTPS with size and time limits, parsing is strict, and a group that cannot be read is marked unknown instead of being written as "power on". It runs hourly next to the old export and writes `history/`:

- `history/table/YYYY-MM.csv` - result table: `region,group,date,h00..h23`, hour codes `0` on, `1` off, `2` off the first half, `3` off the second half
- `history/log/<region>/YYYY-MM.jsonl` - every version of each day's schedule (48 half-hour cells per group: `0` on, `1` off, `2` possible)
- `history/raw/<region>/...` - the text responses each new version came from (images are not kept, only their URL and SHA-256)
- `history/status.json` - last success and last error per region

Regions so far: Kirovohrad, Mykolaiv, Volyn. Run locally: `python -m outages --history history` (add `--svitlobot data` to also write the Svitlobot-format files). Tests: `python -m pytest`.
## License
MIT License
