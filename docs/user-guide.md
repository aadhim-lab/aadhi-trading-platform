# User guide

This guide is for a person who has never used a trading platform. It says what the platform does for you, how to start, and what to do when something looks wrong.

**All money here is simulated.** You cannot pay in, earn or take out real money. No bot, strategy or test can promise a profit.

## How this helps you

You find out whether a trading idea works before any real money is involved.

- **You learn without risk to your savings.** A bad idea costs you simulated money and a little time.
- **You do not need to know trading.** In a guided start you answer two questions, and fixed rules do the testing and the choosing.
- **It works while you do other things.** A bot runs on the server, also when your browser or phone is closed.
- **Losses have limits.** You set how much may be used and lost. A separate risk check looks at every order and can refuse it.
- **You see the true cost.** Results are shown after estimated charges, because many ideas that look good lose money once these are paid.
- **You can see why.** Every order has a record of what was decided and for what reason, also when the answer was no.

What you gain today is knowledge: which rules held up, which did not, and how much a fall feels like. The simulated balance is a score, not income.

## What it cannot do

- It cannot place a real order. Live trading is off.
- It cannot know what prices will do. A strategy that passed its test can still lose.
- It does not give investment advice.
- It cannot hold a loss at an exact figure. When a price jumps, a position is sold later and lower than planned.

## Before you start

You do this once. It takes a few minutes.

1. **Open your invitation.** Accounts are by invitation. Open the link you were sent and choose a password. If your organization has connected its own sign-in, you can choose "Use your organization's account" on the website from then on, with the code from your administrator.
2. **Set up the second sign-in step.** Add the account to an authenticator app on your phone and type the six-digit code it shows. Save the recovery codes somewhere safe. They are shown only once.
That is all. The guided start below makes your account for simulated money and sets your first risk limits with you.

If you would rather do it by hand, open **Accounts** and choose **New paper account**, then open **Risk** and choose **See careful limits** or set your own. Until limits are set, every order is refused.

If you belong to an organisation, an administrator or risk officer sets the limits, and a second person approves strategies and bots.

## The easy way: guided start

Choose this if you are new. You do not run any test yourself.

1. On **Home**, choose **Start with two questions**. You also find it under **Bots** as **Guided start**. If you have no account yet, one for simulated rupees is made for you.
2. Enter the amount the bot may use, and choose the loss you can accept: 5%, 10% or 20%.
3. Choose **Test strategies for me**. The platform tests a fixed list of two strategies on past prices with your amount, after costs. Each one trades Bitcoin, Ethereum, Solana and XRP together and buys less of a coin that moves more. This usually takes a minute or two.
4. Read the answer. It shows every strategy that was tested, also the ones that failed, and your limits in rupees.
5. Under **Let it run by itself**, read the rules, tick the box to approve them and choose **Turn on the autopilot**. If your account has no risk limits yet, careful ones are shown there, and the same step sets them.

If you leave before the end, nothing is lost. Home offers to go on where you left.

In an organisation the last step differs: a second person approves the strategy first.

### What happens in the next 30 days

- Every day the platform repeats the tests on newer prices. Fixed rules name the one strategy that may buy, or none.
- That strategy's bot buys and sells by its own rules. It does not ask you before each order.
- It waits for its own signal, so the first order can take days.
- When a strategy stops passing, its bot buys nothing more and only sells what it holds.
- After 30 days its bots buy nothing more. They do not sell just because the day came: they still sell what they hold by their own rules, the stop loss included. To go on, make a new guided start.

### When no strategy passes

This happens often and nothing is broken. The more strategies are tried, the likelier one looks good by luck, so each has to pass by a wider margin. The money stays in cash, because nothing gave a good reason to buy. The platform keeps testing every day.

If you want to see a bot trade anyway, tick **Also trade while no strategy passes, as practice** before you turn the autopilot on. Those rules did not pass their test, so expect them to lose.

### How your loss is limited

Say you allow 10,000 rupees and accept a loss of 10%, which is 1,000 rupees. The platform splits it in two:

- Each position is sold when its price is 5% below what it cost.
- When closed trades have lost 500 rupees, the bot buys no more.

Together they aim at a loss of at most 1,000 rupees. This is an aim, not a guarantee. A price that jumps can pass it, and trading charges come on top.

## Your own strategy

Choose this if you have an idea of your own. Here you run the test.

1. Open **Strategies** and choose **New strategy**. Start from a template, or describe in your own words when to buy and when to sell. Say what it is for: what it should do, the market, the most money it may use and the largest loss you allow. In your own words, you can write these into the text. You see how everything was understood before you save it, and if you read code, **Show the rules as code** gives every detail. A bot of this strategy cannot be given more money or a larger loss than that.
2. Choose **Test on past prices**. Keep **Walk-forward**: it judges the rules on prices they were not tuned on, so only this kind counts as evidence.
3. Read the **Evidence Card**. It compares your rules with simply buying and holding, and with keeping cash. It also shows the largest fall.
4. Approve the version under **Approval**. This lets bots follow exactly these rules. If you change the rules, test and approve them again.
5. Open **Bots** and choose **New bot**. Say how much it may use, the largest loss and the last day. In the phone app you first give a permission with these limits and approve it, then make the bot.
6. The bot is created stopped. Open it and choose **Start**.

After the last day the bot buys nothing more and still sells what it holds by its own rules. If your rules say nothing about selling and have no stop loss, it keeps what it holds until you sell it under **Trade**.

A bot of your own is not tested again each day. You decide when it stops.

## Price gaps between two exchanges

A price gap bot watches the same share or coin on two exchanges. When the gap is larger than every cost, it buys on the cheaper one and at once sells as much on the dearer one. It works on the two simulated exchanges, SIM and SIM2. Futures and options are not part of it yet.

1. Under **New strategy**, start from the template **Price gap**. It cannot be tested on past prices, so go straight to **Approval**.
2. Under **New bot**, choose the strategy and then **Add everything both simulated exchanges list**. You can also add single pairs, for example BTCINR on SIM and on SIM2.
3. Start the bot. It first puts half of its money into holdings on both exchanges, because it can only sell what it has there.

On the page of the bot, **Price gaps** shows every way round it compared at its last look, what the costs take, and why a gap was left. The result there uses the fees and taxes a real exchange would charge.

If your workspace may see real CoinDCX prices, **Bots** also shows **Real price gaps, watched only**. About once a minute it compares every way to buy a coin and sell it again on that exchange, in rupees and through USDT, after costs. A way that leaves enough twice in a row is picked and then judged on later days only. No order is placed on these prices.

We make these gaps ourselves, so a gain here says nothing about a real market. There most gaps are smaller than the costs, and faster traders close the others. The holdings of the bot rise and fall with the price and can lose far more than the gaps bring in.

## Futures and options

These are contracts on the simulated broad market fund, SIMINDEXETF. They end on a fixed day and are then settled in cash. Everything about them is simulated, and the prices are made up by this platform.

- **By hand**: open **Markets**, choose SIMINDEXETF and look at its option chain. Open one contract to see what one lot gains or loses at its end, at several end prices. Before you confirm an order you see the most it can lose.
- **With a bot**: under **New strategy**, start from one of the templates for futures or options. One buys the future, one buys calls while the trend is up, one buys puts while the trend is down. Then go on as for any strategy of your own. A test needs SIMINDEXETF as its instrument.

A bot only buys and later sells what it bought. It moves to the next contract before one ends. An option can end worth nothing, and then all that was paid for it is lost, so the permission of an options bot must allow a loss of at least one purchase. Several in a row can end that way. The guided start does not use futures or options.

A bot buys no more than is on offer at that moment and does not add to it later. With much money it can hold far less than the test did, and so get another result.

If you stop a bot that holds a contract, nobody sells it for you. The bot names the contract and the day it ends.

## How the balance goes up or down

A made-up example. A bot buys for 10,000 rupees and pays 20 in charges. Later it sells for 10,400 and pays 21 in charges. The balance grows by 359 rupees: 400 gained, less 41 in charges.

If it had sold for 9,600 instead, the balance would have fallen by about 440 rupees. Charges make a gain smaller and a loss larger. That is why trading often is not the same as trading well.

## Checking on it

- **Bots** shows what each bot holds, its result after costs, and what it did at each look at the market, also when it did nothing.
- **Portfolio** shows what the account is worth and what it holds.
- **Costs** shows what trading cost.
- **Alerts**, the bell at the top, tells you what needs you: a limit that was reached, a refused order or a bot that stopped.

Once a week is enough for most people. Judge it over weeks, not by one day.

### Which bots really earn

If the operator allowed your workspace to see real prices, **Bots** also shows the **Track record**. Nobody else sees it. It lists every bot you ever started, also the stopped and the losing ones, with what it brought after costs as if everything it holds were sold now. Next to it stands what the same money would have brought if you had just bought the same things at the start and kept them. Cash would have brought nothing.

Each bot is measured once a day, and a past day is never changed. The verdict stays **Too early to say** for the first 30 measured days and 100 trades. After that a bot has to beat both cash and holding by more than luck usually explains, on real prices. The more bots you try, the more is asked of each, because the best of many looks good by chance. Passing is no promise for tomorrow.

## When buying pauses by itself

- **After 5 losing trades in a row**, the account takes on nothing new for 24 hours. You can change the number in your risk limits.
- **When a price moves far more than on a usual day**, nothing new is bought of that instrument until it calms down.
- **When a loss limit is reached**, orders that add risk are refused.
- **When prices are too old**, new orders are refused.

Selling to reduce a position is not held back by the first three.

## How to stop

- **Pause** a bot: it places no new orders. Orders already waiting can still fill.
- **Stop** a bot: it places no new orders and its waiting orders are cancelled.
- **Turn off the autopilot**: its bots buy nothing more and still sell what they hold by their own rules. It cannot be turned on again; you make a new guided start.
- **Withdraw** a bot's permission, under **Risk**: the bot can place no order at all, not even to sell. This cannot be undone.
- **Emergency stop**, on every screen: refuses new orders at once, for one account or for everything. It stays until someone resumes it on the **Risk** screen.

Stopping does not sell what you hold. While a bot is paused or stopped, after you withdraw its permission, or after an emergency stop, nobody sells for you when the price falls. If you do not want to keep it, sell it under **Trade**. After an emergency stop you must resume first.

## When you are stuck

Choose **What to do next**. It is the question mark at the top of every screen, and Home shows the same list. It looks at your account and tells you in plain words what is waiting, such as missing limits, a refused order, a stopped bot or a permission that ended. Each one has a button to the right place. If only another person may do it, it says who.

It changes nothing by itself. It does not start a stopped bot, change a limit or send an order again, because those stops protect you. If it could not check something, it says so.

## Where to find things

On a computer the sections are at the side. On a phone, the first ones are at the bottom and the rest are under **More**.

- **Home**: the state of your account or workspace.
- **Markets**: prices, charts, your own lists and price alerts.
- **Trade**: place an order by hand and see your orders.
- **Portfolio**: what you hold and what it is worth. For an imported account, there is also a trade check-up here. It describes your past trades: the result after estimated charges, how large your gains and losses were, how long you held, and what you did after a loss compared with after a gain. It is a description and not advice.
- **Strategies**: write rules, test them and approve them.
- **Bots**: start, watch and stop bots.
- **Accounts**: make an account, or import your past trades from a file of your broker. For a broker other than Zerodha you say which column is which. If the file has a trade number, choose it: it keeps a trade from being added twice when two files overlap. Imported trades are for looking back only.
- **Costs**: what trading cost and why.
- **Reports**: files to keep or to give to an accountant.
- **Assistant**: ask about your own records. Each sentence comes with its source. It cannot trade.
- **Risk**: your limits, what your bots may do, and emergency stops.
- **Settings**: your devices, privacy and how the app looks or locks. On the web you can also ask for alerts and a daily summary by email.

## Questions people ask

### Can somebody else check a decision record of mine?

Yes. Open the decision, make a copy and give them the file called **Signed record (JSON)**. They open the page **Check a signed record**, which is linked from the sign-in page, and choose the file. They need no account. The page says whether the record is genuine and what it says. It does not show whose account it is, and it cannot know which other records you did not show. A copy marked "Not for sharing" holds figures from prices that may not be passed on, so keep that one to yourself.

### Can I earn or withdraw real money?

No. Everything is simulated, and real trading is off.

### Are the prices real?

Most people see prices the platform makes up. They hold no pattern to learn from, so a good or bad result on them says nothing about a real market. Some workspaces may use real exchange prices. The app says which prices were used, and the money stays simulated either way.

### Nothing has been bought for days. Is it broken?

Probably not. Open the bot: it gives the reason. The usual ones are that no strategy passes, or that its rules have not seen a signal yet.

### My order was refused. What now?

Read the reason on the order. It says which limit refused it and what you can do. If no risk limits are set, open **Risk** and choose **See careful limits**. Otherwise the limits did their work.

### Can I use my TradingView alerts?

Yes, as ideas. Open **Strategies**, then **Signals from outside**, and choose **Connect TradingView**. Each alert is assessed with the tests of a strategy you name, and you read what came of it. An alert never places an order.

### An order says its outcome is unknown. Should I send it again?

No. The platform is checking what happened to it. Sending it again could buy twice.

### A bot says Halted. What do I do?

Read the reason on the bot first. If you resume it without changing anything, the same thing can halt it again.

### Does closing the app stop my bots?

No. They run on the server. Use **Stop** or **Emergency stop**.

## Words used here

- **Paper account**: an account with simulated money.
- **Strategy**: exact rules for when to buy and when to sell.
- **Bot**: a program that follows one strategy by itself.
- **Autopilot**: the part of a guided start that tests every day and decides which bot may buy.
- **Position**: something you bought and still hold.
- **Stop loss**: the price at which a falling position is sold.
- **Test on past prices**: trying rules on old prices to see what would have happened. It is not a forecast.
- **Largest fall**: how far the value dropped from its highest point before it recovered.
- **Risk limits**: the most the account may use, hold and lose.
