import account_tree from '@material-symbols/svg-400/outlined/account_tree.svg?raw';
import article from '@material-symbols/svg-400/outlined/article.svg?raw';
import bar_chart from '@material-symbols/svg-400/outlined/bar_chart.svg?raw';
import calendar_month from '@material-symbols/svg-400/outlined/calendar_month.svg?raw';
import cancel from '@material-symbols/svg-400/outlined/cancel.svg?raw';
import category from '@material-symbols/svg-400/outlined/category.svg?raw';
import check from '@material-symbols/svg-400/outlined/check.svg?raw';
import check_circle from '@material-symbols/svg-400/outlined/check_circle.svg?raw';
import chevron_right from '@material-symbols/svg-400/outlined/chevron_right.svg?raw';
import close from '@material-symbols/svg-400/outlined/close.svg?raw';
import content_copy from '@material-symbols/svg-400/outlined/content_copy.svg?raw';
import database from '@material-symbols/svg-400/outlined/database.svg?raw';
import description from '@material-symbols/svg-400/outlined/description.svg?raw';
import edit_note from '@material-symbols/svg-400/outlined/edit_note.svg?raw';
import error from '@material-symbols/svg-400/outlined/error.svg?raw';
import fact_check from '@material-symbols/svg-400/outlined/fact_check.svg?raw';
import forum from '@material-symbols/svg-400/outlined/forum.svg?raw';
import history from '@material-symbols/svg-400/outlined/history.svg?raw';
import info from '@material-symbols/svg-400/outlined/info.svg?raw';
import leaderboard from '@material-symbols/svg-400/outlined/leaderboard.svg?raw';
import mail from '@material-symbols/svg-400/outlined/mail.svg?raw';
import monitoring from '@material-symbols/svg-400/outlined/monitoring.svg?raw';
import open_in_new from '@material-symbols/svg-400/outlined/open_in_new.svg?raw';
import play_arrow from '@material-symbols/svg-400/outlined/play_arrow.svg?raw';
import schedule from '@material-symbols/svg-400/outlined/schedule.svg?raw';
import send from '@material-symbols/svg-400/outlined/send.svg?raw';
import settings from '@material-symbols/svg-400/outlined/settings.svg?raw';
import shield from '@material-symbols/svg-400/outlined/shield.svg?raw';
import task_alt from '@material-symbols/svg-400/outlined/task_alt.svg?raw';
import trending_down from '@material-symbols/svg-400/outlined/trending_down.svg?raw';
import trending_flat from '@material-symbols/svg-400/outlined/trending_flat.svg?raw';
import trending_up from '@material-symbols/svg-400/outlined/trending_up.svg?raw';
import upload_file from '@material-symbols/svg-400/outlined/upload_file.svg?raw';

const path = (svg: string) => /d="([^"]+)"/.exec(svg)![1];

export const ICONS = {
  account_tree: path(account_tree),
  article: path(article),
  bar_chart: path(bar_chart),
  calendar_month: path(calendar_month),
  cancel: path(cancel),
  category: path(category),
  check: path(check),
  check_circle: path(check_circle),
  chevron_right: path(chevron_right),
  close: path(close),
  content_copy: path(content_copy),
  database: path(database),
  description: path(description),
  edit_note: path(edit_note),
  error: path(error),
  fact_check: path(fact_check),
  forum: path(forum),
  history: path(history),
  info: path(info),
  leaderboard: path(leaderboard),
  mail: path(mail),
  monitoring: path(monitoring),
  open_in_new: path(open_in_new),
  play_arrow: path(play_arrow),
  schedule: path(schedule),
  send: path(send),
  settings: path(settings),
  shield: path(shield),
  task_alt: path(task_alt),
  trending_down: path(trending_down),
  trending_flat: path(trending_flat),
  trending_up: path(trending_up),
  upload_file: path(upload_file),
};

export type IconName = keyof typeof ICONS;
