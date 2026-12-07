var fs = require("fs");
var path = require("path");

var root = path.join(__dirname, "..");
var failures = [];
function check(name, cond) {
  if (!cond) failures.push(name);
}

var learn = fs.readFileSync(path.join(root, "frontend/learn/index.html"), "utf8");
var home = fs.readFileSync(path.join(root, "frontend/index.html"), "utf8");
var navCss = fs.readFileSync(path.join(root, "frontend/public-auth.css"), "utf8");

check("how it works keeps its url", learn.indexOf('href="https://balancewhiz.com/learn/"') !== -1 || learn.indexOf('href="/learn/"') !== -1);
check("how it works is labeled in the introduction", learn.indexOf("How it works") !== -1 && learn.indexOf("How it works.") === -1);
check("how it works asks for the checking balance", learn.indexOf("Enter your starting balance") !== -1);
check("how it works asks for expected income and expenses", learn.indexOf("Add income and expenses") !== -1);
check("how it works shows the projected balance by day", learn.indexOf("See your forecast") !== -1);
check("how it works shows the sample forecast in motion", learn.indexOf("See your money in motion.") !== -1 && learn.indexOf("Know what to keep in checking and what you can put to work.") !== -1 && learn.indexOf("before making your next financial decision.") === -1 && learn.indexOf("what you&rsquo;ll have available along the way.") === -1 && learn.indexOf("how-it-works-sample-forecast.png") !== -1 && learn.indexOf("how-it-works-sample-forecast-phone.png") !== -1 && learn.indexOf('href="/preview/">Try a sample forecast') !== -1 && learn.indexOf("Explore an interactive sample forecast") === -1 && learn.indexOf("90-day outlook") === -1);
check("how it works gives the hero and forecast step distinct jobs", learn.indexOf("Get a clearer picture of your finances in three simple steps.") !== -1 && learn.indexOf("View your projected balance for every day ahead.") !== -1 && learn.indexOf("Start with today&rsquo;s balance. Add your expected income and expenses.") === -1);
check("how it works describes cash-flow forecasting", learn.indexOf("See how BalanceWhiz helps you forecast your personal cash flow, plan upcoming expenses and know how much money you can put to work.") !== -1);
check("how it works screenshot says buffer", learn.indexOf("stays above the buffer.") !== -1 && learn.indexOf("above the cushion.") === -1);
check("how it works links the forecasting article", learn.indexOf('href="/forecasting-vs-budgeting/"') !== -1);
check("how it works links the safe-to-spend article", learn.indexOf('href="/safe-to-spend/"') !== -1);
check("how it works links the expenses article", learn.indexOf('href="/recurring-and-irregular-expenses/"') !== -1);
check("how it works keeps a closing call to action", learn.indexOf("Ready to see") !== -1);
check("how it works shortens the planning section", learn.indexOf("A clearer financial picture without another time-consuming routine.") !== -1);
check("how it works states the three planning benefits", learn.indexOf("Recurring income and expenses carry forward automatically.") !== -1 && learn.indexOf("Update your actual balance to keep your forecast accurate.") !== -1 && learn.indexOf("Add upcoming expenses or adjust your plans as needed.") !== -1);
check("how it works drops the bordered planning cards", learn.indexOf("learn-rhythm__card") === -1);
check("how it works keeps deeper reading as links", learn.indexOf('href="/forecasting-vs-budgeting/"') !== -1 && learn.indexOf("learn-deeper__list") !== -1 && learn.indexOf("Explore more") !== -1 && learn.indexOf("Cash flow forecasting vs. budgeting") !== -1 && learn.indexOf("How much cash is actually available?") !== -1 && learn.indexOf("Planning for recurring and irregular expenses") !== -1 && learn.indexOf("Go deeper") === -1);

var plans = fs.readFileSync(path.join(root, "frontend/plans/index.html"), "utf8");
check("pricing leads with one plan", plans.indexOf("One plan. Everything you need.") !== -1);
check("pricing supporting line names time and cash", plans.indexOf("Make your money work harder without spending more time managing it.") !== -1);
check("pricing drops interest-account copy", plans.indexOf("interest") === -1);
check("pricing keeps both prices", plans.indexOf(">5.99<") !== -1 && plans.indexOf(">59.99<") !== -1 && plans.indexOf("Save 17%") !== -1 && plans.indexOf("Equivalent to $5.00/month, billed annually") !== -1 && plans.indexOf("save $11.89") !== -1);
check("pricing keeps the signup and sample actions", plans.indexOf('href="/account-setup/?fresh=1"') !== -1 && plans.indexOf('href="/preview/"') !== -1 && plans.indexOf("Start my free forecast") !== -1 && plans.indexOf("Try a sample forecast") !== -1);
check("pricing lists the included forecast tools", plans.indexOf("Everything included") !== -1 && plans.indexOf("Daily cash flow forecasting") !== -1 && plans.indexOf("Personalized checking buffer") !== -1 && plans.indexOf("See how planned changes affect your forecast") !== -1);
check("pricing keeps one reassurance line", plans.indexOf("No bank connection required · About 10 minutes to set up · Cancel anytime") !== -1 && plans.indexOf("Simple pricing. No surprises.") === -1);
check("pricing still discloses the trial", plans.indexOf("Free for 14 days · No credit card required") !== -1);
check("how it works drops the homepage balance card", learn.indexOf("Balance outlook") === -1);
check("how it works drops the repeated bank comparison", learn.indexOf("$4,862") === -1);
check("how it works menu control stays Menu", learn.indexOf(">Menu<") !== -1);
check("how it works nav uses the page name", learn.indexOf(">How It Works<") !== -1);

check("home hero states the positioning", home.indexOf("The right money.") !== -1 && home.indexOf("In the right place.") !== -1 && home.indexOf("At the right time.") !== -1);
check("home hero corrects the indented line", home.indexOf('landing-hero__line--in">In the right place.') !== -1);
check("home supporting line names the cash decision", home.indexOf("how much you can put to work") !== -1);
check("home drops the five-day outlook", home.indexOf("Balance outlook") === -1);
check("home drops the three-step cards", home.indexOf("Add what you know") === -1);
check("home keeps the bank comparison", home.indexOf("$8,400") !== -1 && home.indexOf("&minus;$1,750") !== -1 && home.indexOf("+$2,800") !== -1 && home.indexOf("Planned transfer to savings") !== -1 && home.indexOf("$2,000") !== -1 && home.indexOf("$4,862") === -1);
check("home hero outcome names bills and savings", home.indexOf("Bills covered") !== -1 && home.indexOf("Savings on track") !== -1 && home.indexOf("Bills covered. Savings on track.") === -1 && home.indexOf("Upcoming expenses covered. Cushion maintained.") === -1 && home.indexOf(">Your bank<") === -1);
check("home hero shows the bank balance once", home.indexOf('landing-bank-compare__flowLabel">Today&rsquo;s checking balance<') !== -1 && home.split("Today&rsquo;s checking balance").length === 2);
check("home hero keeps this week", home.indexOf(">This week<") !== -1 && home.indexOf(">Looking ahead<") === -1);
check("home links to how it works", home.indexOf('href="/learn/">How It Works<') !== -1);
check("home caption distinguishes the bank from the forecast", home.indexOf("Your bank shows today&rsquo;s balance.") !== -1 && home.indexOf('landing-bank-compare__supportLine--possible">BalanceWhiz shows what&rsquo;s possible.') !== -1);
check("home simplifies the money section", home.indexOf("Make managing your money simpler.") !== -1 && home.indexOf("See what&rsquo;s coming, what you need to keep in checking and what you can put to work &mdash; all in one place.") !== -1 && home.indexOf("When is that next insurance payment due?") === -1 && home.indexOf("No complicated budgets or spreadsheets required.") === -1);
check("home keeps one sample forecast link", home.indexOf("Try a sample forecast") !== -1);
check("home menu control stays Menu", home.indexOf(">Menu<") !== -1);

check("mobile header auth buttons match the menu pill", navCss.indexOf(".top-nav__actions:has(.public-nav) > a.top-nav__logout") !== -1 && navCss.indexOf("border-radius: 999px") !== -1 && navCss.indexOf("line-height: 1") !== -1);
check("mobile menu marks the current page", navCss.indexOf('.public-nav__link[aria-current="page"]') !== -1);
check("current mobile item is more than a font-weight change", navCss.indexOf("rgba(255, 255, 255, 0.18)") !== -1);

if (failures.length) {
  throw new Error(failures.join("; "));
}
