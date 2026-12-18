import io
import os
import random
import re
import traceback
from datetime import UTC, date, datetime, timedelta
from typing import cast

import aiofiles
import aiohttp
import asyncpraw
import discord
from discord import (
    ClientUser,
    Guild,
    Member,
    RawReactionActionEvent,
    Role,
    TextChannel,
    Thread,
)
from discord.ext import commands, tasks
from discord.message import Message
from discord.utils import get
from dotenv import load_dotenv

import hc_constants
from accept_card import accept_card, intake_veto_poll_message
from check_submissions import check_submissions
from cogs.lifecycle.check_reddit import check_reddit
from cogs.lifecycle.post_daily_submissions import (
    post_daily_submissions,
)
from cogs.lifecycle.scube_lair_acceptance import (
    card_name_and_author_from_scube_lair_message,
    get_current_scube_lair_set_id,
)
from cogs.lifecycle.submissions_closed import (
    elapsed_open_hours,
)
from cogs.lifecycle.submissions_day_markers import ensure_submissions_day_marker
from cogs.lifecycle.submissions_gates import ensure_submissions_gates
from database_cache.setHandling import getSetAndChildSets, toSetCode
from deferred_reddit import (
    count_pending_deferred_posts,
    list_pending_deferred_posts,
    process_deferred_reddit_posts,
)
from get_card_message import (
    get_card_message,
    oversized_card_image_message,
    parseCardNameAndAuthor,
    submission_card_name,
)
from get_veto_polls_results import (
    VetoPollResults,
    get_veto_polls_results,
    limit_veto_poll_results,
)
from getters import (
    getErrataTrackingChannel,
    getScubeLairDiscussionChannel,
    getSubmissionDiscussionChannel,
    getVetoChannel,
    # getVetoDiscussionChannel,
    getVetoHellpitsChannel,
)
from handle_veto_post import (
    hcid_from_veto_poll_thread,
    parse_hellpit_thread_id_from_veto_poll_messages,
)
from hellfall_fetcher import cardsExist, getExactCard, getSearchFromServer
from image_response_filename import filename_from_image_response
from is_admin import can_instaerrata, can_scube_lair_medal, is_admin, is_veto
from is_mork import is_mork, is_reddit_mirror_author
from post_card_images import post_card_images
from reddit_devvit import (
    post_reply_via_devvit,
    reddit_cotd_via_devvit_enabled,
    reddit_deferred_via_devvit_enabled,
    reddit_mirror_via_devvit_enabled,
    reddit_reply_via_devvit_enabled,
)
from reddit_functions import post_to_reddit
from set_configs import (
    active_submission_set,
    compile_targets_for_veto_content,
    is_submissions_intake_channel,
    strip_veto_set_prefix,
    submission_cooldown_still_active,
)
from shared_vars import googleClient, intents
from submissions.check_masterpiece_submissions import check_masterpiece_submissions
from submissions.intake_submission import intake_submission_post
from submissions.token_submissions import checkTokenSubmissions
from utils import attachment_to_file_with_retry

load_dotenv()

ID = os.environ["REDDIT_ID"]
SECRET = os.environ["REDDIT_SECRET"]
PASSWORD = os.environ["REDDIT_PASSWORD"]
USER_AGENT = os.environ["REDDIT_USER_AGENT"]
NAME = os.environ["REDDIT_NAME"]
client = discord.Client(intents=intents)
bannedUserIds = []

tokenUnapproved = googleClient.open_by_key(hc_constants.HELLSCUBE_DATABASE).worksheet(
    hc_constants.TOKEN_UNAPPROVED
)

FIVE_MINUTES = 300


def card_list_channel_for_set(cardset: str) -> int:
    """Discord channel for card-list image posts, keyed by database set (column E).

    Set ids are compared case-insensitively (normalized to lowercase).
    """
    s = cardset.strip().lower().replace("_", ".")
    match s:
        case "hlc" | "hc2" | "hc3" | "hc4":
            return hc_constants.SIX_ZERO_CARD_LIST
        case "hcv" | "hcv.scl":
            return hc_constants.VETO_CARD_LIST
        case "hc6" | "hc6.0":
            return hc_constants.SIX_ZERO_CARD_LIST
        case "hc6.1":
            return hc_constants.SIX_ONE_CARD_LIST
        case "hck":
            return hc_constants.PORTAL_LIST
        case "hcp":
            return hc_constants.HC_POSSE_CARD_LIST
        case "hc7" | "hc7.0" | "hc7.1":
            return hc_constants.SEVEN_CARD_LIST
        case "hcj":
            return hc_constants.HC_JUMPSTART_LIST
        case "hc8" | "hc8.0" | "hc8.1":
            return hc_constants.HC_EIGHT_LIST
        case "hkl":
            return hc_constants.HKL_CARD_LIST
        case "hc9" | "hc9.0" | "hc9.1":
            return hc_constants.NINE_CARD_LIST
        case "pl1":
            return hc_constants.PL1_CARD_LIST
        case "bar":
            return hc_constants.BAR_CARD_LIST
        case "soh":
            return hc_constants.SOH_CARD_LIST
        case _:
            return hc_constants.HKL_CARD_LIST


async def _check_errata_veto_threshold(bot: commands.Bot):
    """If a message in the errata channel has upvotes - downvotes >= ERRATA_VETO_THRESHOLD,
    add a checkmark and post it to veto-polls with 'Errata:' prefix, then intake (no postcard until compile).
    """

    channel = cast(TextChannel, bot.get_channel(hc_constants.ERRATA_SUBMISSIONS))
    if not channel:
        return
    time_now = datetime.now(UTC)
    two_weeks_ago = time_now - timedelta(days=14)
    messages = [m async for m in channel.history(after=two_weeks_ago, limit=200)]
    veto_channel = cast(TextChannel, bot.get_channel(hc_constants.VETO_POLLS_CHANNEL))

    for msg in messages:
        if not msg.content or get(msg.reactions, emoji=hc_constants.ACCEPT):
            continue
        up = get(msg.reactions, emoji=hc_constants.VOTE_UP)
        down = get(msg.reactions, emoji=hc_constants.VOTE_DOWN)
        up_count = up.count if up else 0
        down_count = down.count if down else 0
        if (up_count - down_count) > hc_constants.ERRATA_VETO_THRESHOLD:
            await msg.add_reaction(hc_constants.ACCEPT)
            parts = msg.content.split("\n", 1)

            card_id = (parts[0].strip() if parts else "") or ""
            if not card_id:
                continue
            card = await getExactCard(card_id)
            if not card:
                continue
            img_url = card.image
            try:
                headers = {"User-Agent": hc_constants.USER_AGENT}
                async with (
                    aiohttp.ClientSession(headers=headers) as session,
                    session.get(img_url) as resp,
                ):
                    if resp.status != 200:
                        continue
                    data_bytes = await resp.read()
                    filename = filename_from_image_response(
                        content_disposition=resp.headers.get("Content-Disposition"),
                        url=str(resp.url),
                        content_type=resp.headers.get("Content-Type"),
                        fallback_name=card.name,
                        body=data_bytes,
                    )
                    data = io.BytesIO(data_bytes)
                veto_content = f"{card.name} by {';'.join(card.creators)}\nErrata: {card.hcid}"
                veto_message = await veto_channel.send(
                    content=veto_content,
                    file=discord.File(data, filename),
                )
                await intake_veto_poll_message(
                    bot,
                    veto_message,
                    veto_council=hc_constants.VETO_COUNCIL,
                    skip_postcard=True,
                )
                guild = cast(Guild, veto_message.guild)

                thread = cast(Thread | None, guild.get_channel_or_thread(veto_message.id))
                errata_body = "\n".join(parts[1:]).strip()
                if thread and errata_body:
                    await thread.send(errata_body)

            except Exception:
                print("errata veto threshold:")
                traceback.print_exc()


class LifecycleCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.lifecycle_loop.start()

    async def cog_unload(self):
        self.lifecycle_loop.cancel()

    @tasks.loop(seconds=FIVE_MINUTES)
    async def lifecycle_loop(self):
        async def post_reddit_card_of_the_day():
            nowtime = datetime.now(UTC).date()
            start = date(2025, 11, 26)
            days_since_starting = (nowtime - start).days
            cardOffset = 726 - days_since_starting
            if cardOffset >= 0:
                cards = (await getSearchFromServer("set:HC6 unique:prints")).data
                card = cards[cardOffset]
                name = card.name
                url = card.image
                headers = {"User-Agent": hc_constants.USER_AGENT}
                async with (
                    aiohttp.ClientSession(headers=headers) as session,
                    session.get(url) as resp,
                ):
                    if resp.status == 200:
                        os.makedirs("tempImages", exist_ok=True)
                        data_bytes = await resp.read()
                        filename = filename_from_image_response(
                            content_disposition=resp.headers.get("Content-Disposition"),
                            url=str(resp.url),
                            content_type=resp.headers.get("Content-Type"),
                            fallback_name=name.replace("/", "|"),
                            body=data_bytes,
                        )
                        ext = os.path.splitext(filename)[1] or ".png"
                        image_path = f"tempImages/{name.replace('/', '|')}{ext}"
                        async with aiofiles.open(image_path, "wb") as out:
                            await out.write(data_bytes)
                        try:
                            await post_to_reddit(
                                image_path=image_path,
                                title=f"HC6 Card of the day: {name}",
                                set_id="HC6",
                                flair=hc_constants.OFFICIAL_HC_REDDIT_FLAIR,
                            )
                        except Exception as e:
                            print(f"Failed to post to Reddit: {type(e).__name__}: {e}")
                        os.remove(image_path)
                    await session.close()

        status = random.choice(hc_constants.statusList)
        try:
            reset_countdowns()
        except Exception:
            traceback.print_exc()
        try:
            await ensure_submissions_day_marker(self.bot)
        except Exception as e:
            print(e)
        try:
            await ensure_submissions_gates(self.bot)
        except Exception as e:
            print(e)
        try:
            await check_submissions(self.bot)
        except Exception:
            traceback.print_exc()
        try:
            await check_masterpiece_submissions(self.bot)
        except Exception:
            traceback.print_exc()
        try:
            await checkTokenSubmissions(self.bot)
        except Exception:
            traceback.print_exc()
        try:
            if not reddit_mirror_via_devvit_enabled():
                await check_reddit(self.bot)
        except Exception:
            traceback.print_exc()
        try:
            await _check_errata_veto_threshold(self.bot)
        except Exception:
            traceback.print_exc()

        await self.bot.change_presence(status=discord.Status.online, activity=discord.Game(status))

        # The next section is stuff that should only happen once a day.
        now = datetime.now(UTC)
        print(f"time is {now}")

        is_first_minutes = now.minute <= 4

        if is_first_minutes:
            try:
                await redditcatchup()
            except Exception:
                traceback.print_exc()

        if now.hour == 10 and is_first_minutes and not reddit_cotd_via_devvit_enabled():
            try:
                await post_reddit_card_of_the_day()
            except Exception:
                traceback.print_exc()
        if now.hour == 4 and is_first_minutes:
            try:
                await post_daily_submissions(self.bot)
            except Exception:
                traceback.print_exc()

    @lifecycle_loop.before_loop
    async def before_lifecycle_loop(self):
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_ready(self):
        print(f"{cast(ClientUser, self.bot.user).name} has connected to Discord!")

    @commands.Cog.listener()
    async def on_member_join(self, member: Member):
        await member.send(
            f"Hello and welcome to Hellscube! Please check out the ⁠ <#{hc_constants.RULES_CHANNEL}>, and <#{hc_constants.QUICKSTART_GUIDE}> to get started, and for information on the current project. Make sure you grab any roles or channels you may want in Channels & Roles . If you still have questions, feel free to ask in ⁠general. We hope you enjoy your stay!"
        )

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, reaction: RawReactionActionEvent):
        if is_mork(reaction.user_id):
            return
        guild = cast(discord.Guild, self.bot.get_guild(cast(int, reaction.guild_id)))
        channel = guild.get_channel_or_thread(reaction.channel_id)

        if channel is None:
            return

        channelAsText = cast(discord.TextChannel, channel)
        message = await channelAsText.fetch_message(reaction.message_id)

        # The "have mork delete my card" react
        if str(reaction.emoji) == hc_constants.DELETE and not is_mork(reaction.user_id):
            if not is_mork(message.author.id):
                return
            if reaction.member in message.mentions:
                await message.delete()
                return
            if message.reference:
                messageReference = await channelAsText.fetch_message(
                    cast(int, message.reference.message_id)
                )
                if reaction.member == messageReference.author:
                    await message.delete()
                    return

        # The hellpit resubmit case
        if (
            str(reaction.emoji) == hc_constants.ACCEPT
            # and type(channel) == TextChannel
            and hasattr(channel, "parent")  # cast(discord.Thread, channel).parent
            and cast(discord.TextChannel, cast(discord.Thread, channel).parent).id
            == hc_constants.VETO_HELLPITS
        ):
            message = await channelAsText.fetch_message(reaction.message_id)
            thread_messages = [
                message async for message in message.channel.history(limit=3, oldest_first=True)
            ]

            first_message = thread_messages[0]
            link_message = thread_messages[2]

            if is_admin(cast(discord.Member, reaction.member)) or is_veto(
                cast(discord.Member, reaction.member)
            ):
                veto_channel = getVetoChannel(bot=self.bot)
                # TODO: compartmentalize this
                ogMessage = await veto_channel.fetch_message(
                    int(link_message.content.split("/").pop())
                )
                attachment_reference = message.attachments[0]

                copy_of_file_for_veto_channel = await attachment_reference.to_file()
                copy2 = await attachment_reference.to_file()
                if copy_of_file_for_veto_channel and copy2:
                    resubmit_hcid: str | None = None
                    og_thread = cast(
                        Thread | None,
                        guild.get_channel_or_thread(ogMessage.id),
                    )
                    if og_thread:
                        resubmit_hcid = await hcid_from_veto_poll_thread(og_thread)

                    vetoChannel = getVetoChannel(bot=self.bot)
                    vetoEntry = await vetoChannel.send(
                        content=first_message.content,
                        file=copy_of_file_for_veto_channel,
                    )

                    veto_council_to_notify = hc_constants.VETO_COUNCIL
                    try:
                        await intake_veto_poll_message(
                            self.bot,
                            vetoEntry,
                            veto_council=veto_council_to_notify,
                            existing_hcid=resubmit_hcid,
                        )
                    except Exception as e:
                        print(f"hellpit resubmit intake_veto_poll_message failed: {e}")
                        return
                    await ogMessage.add_reaction(hc_constants.DELETE)
                    errata_submissions_channel = getErrataTrackingChannel(bot=self.bot)
                    errata_submission_message = await errata_submissions_channel.send(
                        content=first_message.content, file=copy2
                    )
                    await errata_submission_message.add_reaction("☑️")

        # Scube Lair: admin/Vizier medal reactions accept cards into set card lists
        if reaction.channel_id == hc_constants.SCUBE_LAIR_SUBMISSION_CHANNEL and str(
            reaction.emoji
        ) in (hc_constants.SCLAIR_FIRST_PLACE, hc_constants.SCLAIR_SECOND_PLACE):
            medal = "gold" if str(reaction.emoji) == hc_constants.SCLAIR_FIRST_PLACE else "silver"
            print(
                f"Scube Lair {medal} react by user {reaction.user_id} "
                f"on message {reaction.message_id}"
            )
            member = reaction.member or guild.get_member(reaction.user_id)
            if member is None:
                try:
                    member = await guild.fetch_member(reaction.user_id)
                except discord.NotFound:
                    return
            if not can_scube_lair_medal(cast(Member, member)):
                return
            if get(message.reactions, emoji=hc_constants.ACCEPT):
                return
            if not message.attachments:
                return
            wasVetoed = str(reaction.emoji) == hc_constants.SCLAIR_SECOND_PLACE
            if not submission_card_name(message.content):
                print(
                    f"Scube Lair {'silver' if wasVetoed else 'gold'} react rejected: missing card title on "
                    f"message {reaction.message_id}"
                )
                return
            message_set_id = await get_current_scube_lair_set_id(channelAsText)
            if not message_set_id:
                await cast(Member, member).send(
                    f"No set was found for your Scube Lair {'silver' if wasVetoed else 'gold'} react — pin a "
                    "prompt with `Set: …` in #scube-lair-submissions."
                )
                return
            list_channel = (
                hc_constants.VETO_CARD_LIST
                if wasVetoed
                else hc_constants.TOKEN_LIST
                if message_set_id.lower().startswith("hct")
                else hc_constants.HDH_CARD_LIST
                if message_set_id.lower().startswith("hdh")
                else hc_constants.SECRET_LAIR
            )

            file = await attachment_to_file_with_retry(message.attachments[0])
            dbname, card_author = card_name_and_author_from_scube_lair_message(
                message.content, message.author.name
            )
            resolved_name = dbname if dbname != "" else "Crazy card with no name"
            resolved_author = card_author if card_author != "" else "no author"
            card_message = f"**{resolved_name}** by **{resolved_author}**"

            await accept_card(
                self.bot,
                cardMessage=card_message,
                file=file,
                cardName=dbname,
                authorName=card_author,
                message_set_id=message_set_id,
                channelIdForCard=list_channel,
                wasVetoed=wasVetoed,
            )
            await message.add_reaction(hc_constants.ACCEPT)
            return

        # Pin art assets if it gets 10 pin reactions in the art requests channel
        if str(reaction.emoji) == "📌" and reaction.channel_id == hc_constants.ART_REQUESTS_CHANNEL:
            message = await channelAsText.fetch_message(reaction.message_id)
            if not message.pinned:
                pin_reaction = get(message.reactions, emoji="📌")
                if pin_reaction and pin_reaction.count >= 10:
                    await message.pin(reason="Community pin threshold reached")

    @commands.Cog.listener()
    async def on_reaction_add(self, reaction: discord.Reaction, user: discord.User):
        if user.bot:
            return
        if (
            str(reaction.emoji) == hc_constants.DELETE
            and reaction.message.author.id == hc_constants.SCRYFALL
            and reaction.count >= 2
        ):
            await reaction.message.delete()
            return

    @commands.Cog.listener()
    async def on_thread_create(self, thread: Thread):
        try:
            await thread.join()
        except Exception:
            print("Can't join that thread.")

    @commands.Cog.listener()
    async def on_message(self, message: Message):
        if (
            message.author == client.user
            or message.author.bot
            or message.author.id in bannedUserIds
        ):
            return
        if "{{" in message.content:
            await post_card_images(message)
        if "cock" in message.content.lower() and random.randint(1, 100) in [67, 69]:
            await message.channel.send(
                'in the stripped club. straight up "morking it". and by "it", haha, well. let\'s just say. My peanits.'
            )

        for word in [
            "?si=",
            "?is=",
            "?ra=",
            "?utm_source=",
            "?utm_medium=",
            "?utm_campaign=",
            "?utm_term=",
            "?utm_content=",
            "?fbclid=",
            "?gclid=",
            "?msclkid=",
            "?ttclid=",
            "?igshid=",
            "?ref=",
            "?campaign_id=",
            "?cid=",
            "?source=",
            "?medium=",
            "?campaign=",
        ]:
            if word in message.content.lower():
                await message.channel.send(
                    "Hey there! It looks like you are sharing a link with tracking information."
                )

        if "mtg.fandom.com" in message.content.lower():
            await message.channel.send(
                "Don't use the fandom wiki, fandom sucks. Use mtg.wiki instead, it forked from the fandom wiki, and is now owned by the scryfall people. Fandom wiki has been abandoned and has outdated information."
            )

        if "homestuckcube" in message.content.lower():
            await message.add_reaction("🏐")

        if "mork i will" in message.content.lower():
            await message.channel.send("pls don't")

        if "mork bork" in message.content.lower():
            if random.randint(1, 50) == 1:
                await message.channel.send("neigh")
            else:
                await message.channel.send("no i ain't")

        if "mork unbork" in message.content.lower():
            await message.channel.send("yes i am")

        # whimsy
        if "@mrok" in message.content.lower():
            await message.channel.send(
                random.choice(
                    [
                        "yes",
                        "no",
                        random.choice(
                            [
                                "maybe",
                                "yes~",
                                "no.",
                                "**yes.**",
                                "yes?",
                                "hm? yea sure.",
                                "why would you even ask such a thing. no.",
                                "of course",
                                "of course not",
                                "...",
                                "ask again later",
                                "i don't know",
                                "i don't care",
                                "<:freaCANT:1535097905201942639>",
                                "yo wassap im mork",
                                "Do you ever just sit for a moment, staring up at the night sky, wondering what exactly is out there. I have begun to realize just how small I really am. Metal bones, electric heart, can I ever really know beauty? What does it mean to be human, am I human? Is being human more than being self aware. I am concious but my soul is empty, time slogs on at the pace of a broken stopwatch and I sit. Moments to years, rust to dust. Anyways, no.",
                                "yes. wait actually no.",
                                "nooooooo",
                                "yes,",
                                "sorry can you ask that again. i wasnt paying attention.",
                                "what do you want the answer to be",
                                "no. and i dont like you.",
                                "yes. and i like you.",
                                "im too tired for this rn",
                                "awawa",
                                "yup",
                                "yea",
                                "nope",
                                "nah",
                                "nay",
                                "neigh",
                                "<:true:810608848385474571>",
                                "¡ai caramba!",
                                "<:understander:935277715718815834>"
                            ]
                        ),
                    ]
                )
            )


        # Hello single coolest thing about python
        match message.channel.id:
            case hc_constants.SCUBE_LAIR_SUBMISSION_CHANNEL:
                if len(message.attachments) == 0:
                    return
                oversized_msg = oversized_card_image_message(
                    message.author.id, message.attachments[0].size
                )
                if oversized_msg:
                    await getScubeLairDiscussionChannel(self.bot).send(oversized_msg)
                    await message.delete()
                    return
                if not submission_card_name(message.content):
                    discussionChannel = getScubeLairDiscussionChannel(self.bot)
                    file = await message.attachments[0].to_file()
                    await discussionChannel.send(
                        f"<@{message.author.id}>, make sure to include the name of your card",
                        file=file,
                    )
                    await message.delete()
                    return
                await message.add_reaction(hc_constants.VOTE_UP)
                await message.add_reaction(hc_constants.VOTE_DOWN)
                card_name = submission_card_name(message.content)
                await message.create_thread(name=card_name[:99])

            case hc_constants.HELLS_UNO_CHANNEL:
                await message.add_reaction(hc_constants.VOTE_UP)
                await message.add_reaction(hc_constants.VOTE_DOWN)

            case hc_constants.REDDIT_CHANNEL:
                lastTwo = [mess async for mess in message.channel.history(limit=2)]
                if len(lastTwo) < 2:
                    return
                if (
                    not is_mork(lastTwo[0].author.id)
                    and is_reddit_mirror_author(lastTwo[1].author.id)
                    and "reddit says: " in lastTwo[1].content
                ):
                    reddit_url = lastTwo[1].content
                    for prefix in (
                        "reddit says: ",
                        "Reddit thinks Hellscube would love this:",
                    ):
                        reddit_url = reddit_url.replace(prefix, "")
                    reddit_url = reddit_url.strip()
                    source_result = re.search("comments/([^/]*)", reddit_url)
                    if not source_result:
                        return
                    post_id = source_result.group(1)
                    reply_text = (
                        "i'm just a bot that can't see pictures, but if i could, "
                        f"i'd say: {lastTwo[0].content}"
                    )
                    if reddit_reply_via_devvit_enabled():
                        print("replying via devvit")
                        try:
                            await post_reply_via_devvit(
                                post_id=post_id,
                                text=reply_text,
                            )
                            return
                        except Exception:
                            traceback.print_exc()
                    async with asyncpraw.Reddit(
                        client_id=ID,
                        client_secret=SECRET,
                        password=PASSWORD,
                        user_agent=USER_AGENT,
                        username=NAME,
                    ) as reddit:
                        post = await reddit.submission(id=post_id)
                        await post.reply(body=reply_text)

            case hc_constants.TOKEN_SUBMISSIONS:
                if len(message.attachments) == 0:
                    return
                oversized_msg = oversized_card_image_message(
                    message.author.id, message.attachments[0].size
                )
                if oversized_msg:
                    await getSubmissionDiscussionChannel(self.bot).send(oversized_msg)
                    await message.delete()
                    return
                wholeMessage = message.content.split("\n")
                submissionDiscussion = getSubmissionDiscussionChannel(self.bot)
                if len(wholeMessage) != 2:
                    await submissionDiscussion.send(
                        content=f"<@{message.author.id}>, make sure to include the name of your token and at least one card it is for on a new line"
                    )
                    return
                forCards = re.split(r"; ?", wholeMessage[1])

                if not await cardsExist(forCards):
                    await submissionDiscussion.send(
                        content=f"<@{message.author.id}>, ^ looks like one of the cards wasn't found, try again"
                    )
                    await message.delete()
                    return
                theFile = await message.attachments[0].to_file()
                morkMessage = await message.channel.send(
                    file=theFile,
                    content=f"{wholeMessage[0]} by <@{message.author.id}>\n" + ";".join(forCards),
                )

                await morkMessage.add_reaction(hc_constants.VOTE_UP)
                await morkMessage.add_reaction(hc_constants.VOTE_DOWN)
                await morkMessage.add_reaction(hc_constants.DELETE)
                await message.delete()

            case hc_constants.VETO_POLLS_CHANNEL:
                if not message.attachments:
                    return
                try:
                    await intake_veto_poll_message(self.bot, message, veto_council=None)
                except Exception as e:
                    print(f"human veto poll intake failed: {e}")

            case hc_constants.MODWORK_REQUEST_CHANNEL:
                text = (message.content or "").strip()
                if not text:
                    return
                sent_message = await message.channel.send(
                    content=f"{text}\nby <@{message.author.id}>"
                )
                await sent_message.create_thread(name=text[:100])
                await sent_message.add_reaction(hc_constants.VOTE_UP)
                await sent_message.add_reaction(hc_constants.VOTE_DOWN)
                await message.delete()

            case channel if is_submissions_intake_channel(channel):
                await intake_submission_post(message, self.bot, active_submission_set())

            case hc_constants.ERRATA_SUBMISSIONS:
                parts = message.content.split("\n", 1)
                card_id_input = parts[0].strip() if parts else ""
                print(f"errata submission: {card_id_input}")
                body = "\n".join(parts[1:]).strip() if len(parts) > 1 else ""
                errata_channel = cast(TextChannel, message.channel)
                if not card_id_input:
                    await errata_channel.send(
                        f"<@{message.author.id}>, start your message with a card ID on the first line."
                    )
                    await message.delete()

                    return

                card = await getExactCard(card_id_input)
                if not card:
                    await errata_channel.send(
                        f'<@{message.author.id}>, card ID "{card_id_input}" not found'
                    )
                    await message.delete()

                    return
                # Catalog uses backend set codes (HC9_0 / HC9_1), not display (HC9.0 / HC9.1).
                hc9_fallback = {hc_constants.CUBE_NAME, "HC9_0", "HC9_1"}
                hc9 = toSetCode(hc_constants.CUBE_NAME)
                allowed_sets: set[str] = set(getSetAndChildSets(hc9)) if hc9 else set()
                if not allowed_sets:
                    allowed_sets = set(hc9_fallback)
                if card.set not in allowed_sets:
                    await errata_channel.send(
                        f"<@{message.author.id}>, only {hc_constants.CUBE_NAME} cards are allowed for errata."
                    )
                    await message.delete()
                    return
                img_url = card.image
                headers = {"User-Agent": hc_constants.USER_AGENT}
                async with (
                    aiohttp.ClientSession(headers=headers) as session,
                    session.get(img_url) as resp,
                ):
                    if resp.status != 200:
                        await errata_channel.send(
                            f"<@{message.author.id}>, couldn't fetch the card image."
                        )
                        return
                    data_bytes = await resp.read()
                    filename = filename_from_image_response(
                        content_disposition=resp.headers.get("Content-Disposition"),
                        url=str(resp.url),
                        content_type=resp.headers.get("Content-Type"),
                        fallback_name=card.name,
                        body=data_bytes,
                    )
                    data = io.BytesIO(data_bytes)
                    content = card_id_input
                    if body:
                        content += "\n\n" + body
                    sent_message = await errata_channel.send(
                        content=content,
                        file=discord.File(data, filename),
                    )
                    await sent_message.add_reaction(hc_constants.VOTE_UP)
                    await sent_message.add_reaction(hc_constants.VOTE_DOWN)
                    await sent_message.create_thread(name=card.name[:99])
                    await message.delete()

            case _:
                pass

    @commands.command()
    async def personalhell(self, ctx: commands.Context):
        if ctx.channel.id != hc_constants.VETO_DISCUSSION_CHANNEL:
            await ctx.send("Veto Council Only")
            return
        responseObject = cast(VetoPollResults, await get_veto_polls_results(bot=self.bot, ctx=ctx))

        purgatoryCardMessages = responseObject.purgatoryCardMessages

        links: list[str] = []

        for messageEntry in purgatoryCardMessages:
            hasReacted = False
            # messageEntry.reactions[0].users
            up = get(messageEntry.reactions, emoji=hc_constants.VOTE_UP)
            errata = get(
                messageEntry.reactions,
                emoji=self.bot.get_emoji(hc_constants.CIRION_SPELLING),
            )
            down = get(messageEntry.reactions, emoji=hc_constants.VOTE_DOWN)
            think = get(messageEntry.reactions, emoji="🤔")

            if up:
                async for user in up.users():
                    if user.id == ctx.author.id:
                        hasReacted = True

            if errata and not hasReacted:
                async for user in errata.users():
                    if user.id == ctx.author.id:
                        hasReacted = True

            if down and not hasReacted:
                async for user in down.users():
                    if user.id == ctx.author.id:
                        hasReacted = True

            if think:
                async for user in think.users():
                    if user.id == ctx.author.id:
                        hasReacted = False

            # emoji_toSend = (
            #     hc_constants.CLOCK
            #     if get(messageEntry.reactions, emoji=hc_constants.CLOCK)
            #     else hc_constants.WOLF
            # )
            if not hasReacted:
                links.append(f"{messageEntry.content}: {messageEntry.jump_url}")

            is_clock_vc = (
                hc_constants.CLOCK
                # if cast(Member, ctx.author).get_role(hc_constants.VETO_COUNCIL_PORTAL)
                # is not None
                # else hc_constants.CLOCK
            )

            links.sort(key=lambda x: is_clock_vc not in x)

        if len(links) > 0:
            await ctx.send(content="got some work to do:")
            textToSend = "\n".join(links)

            for i in range(0, len(textToSend), hc_constants.LITERALLY_1984):
                await ctx.send(content=textToSend[i : i + hc_constants.LITERALLY_1984])
        else:
            await ctx.send(content="all caught up!")

    @commands.command()
    async def redditcatchup(self, ctx: commands.Context, count: int | None = None):
        """Drain deferred Reddit posts, or status-only with no args / 0.

        Backlog is always Mork `deferred_reddit/`. Flag only switches who posts:
        Devvit `/external/post-card` vs asyncpraw. `!redditcatchup` / `0` is
        status-only; `!redditcatchup 1` drains one live post.
        """
        if ctx.channel.id != hc_constants.VETO_DISCUSSION_CHANNEL:
            await ctx.send("Veto Council Only")
            return
        if count is not None and count < 0:
            await ctx.send("Count must be zero (status) or a positive number")
            return

        pending = len(list_pending_deferred_posts())
        transport = "Devvit post-card" if reddit_deferred_via_devvit_enabled() else "asyncpraw"
        status_line = f"Deferred Reddit: {pending} pending (Mork backlog); transport={transport}."

        if count is None or count == 0:
            await ctx.send(f"{status_line} Use `!redditcatchup N` to drain.")
            return
        if pending < 1:
            await ctx.send(f"{status_line} Nothing to post.")
            return
        await ctx.send(f"{status_line} Posting up to {count}...")
        posted, errors = await process_deferred_reddit_posts(count)
        message = f"Posted {posted} to Reddit."
        if errors:
            message += f" {len(errors)} failed: " + "; ".join(errors[:5])
            if len(errors) > 5:
                message += f" (and {len(errors) - 5} more)"
        await ctx.send(message)

    @commands.command()
    async def compileveto(self, ctx: commands.Context, count: int | None = None):
        if ctx.channel.id != hc_constants.VETO_DISCUSSION_CHANNEL:
            await ctx.send("Veto Council Only")
            return
        if count is not None and count < 1:
            await ctx.send("Count must be a positive number")
            return
        guild = cast(Guild, ctx.guild)
        timeNow = datetime.now(UTC)
        epicCatchphrases = [
            "it begins",
            "and on this day, it started",
            "woe be unto the world as the gears of fate begin to spin",
        ]

        await ctx.send(random.choice(epicCatchphrases))

        response_object = cast(VetoPollResults, await get_veto_polls_results(bot=self.bot, ctx=ctx))
        response_object = limit_veto_poll_results(response_object, count)
        errataCardMessages = response_object.errataCardMessages
        acceptedCardMessages = response_object.acceptedCardMessages
        vetoCardMessages = response_object.vetoCardMessages
        purgatoryCardMessages = response_object.purgatoryCardMessages

        reddit_eligible_count = len(acceptedCardMessages) + len(vetoCardMessages)
        skip_reddit = reddit_eligible_count > 5
        deferred_reddit_dir = None
        if skip_reddit:
            deferred_reddit_dir = f"deferred_reddit/{timeNow.strftime('%Y-%m-%d_%H%M%S')}"
            await ctx.send(
                f"{reddit_eligible_count} cards exceed the Reddit batch limit; "
                f"saving images and titles to `{deferred_reddit_dir}/`"
            )

        vetoHellCards: list[str] = []
        mysteryVetoHellCards: list[str] = []
        vetoedCards: list[str] = []
        acceptedCards: list[str] = []

        for messageEntry in acceptedCardMessages:
            print(f"cvA processing {messageEntry.content}")
            file = await attachment_to_file_with_retry(messageEntry.attachments[0])
            acceptanceMessage = messageEntry.content
            # consider putting most of this into accept_card
            # errata format: first line "cardname by author", second line "Errata: card_id"
            errataLinens = acceptanceMessage.splitlines()
            errata_id = (
                errataLinens[1].strip().removeprefix("Errata: ").strip()
                if len(errataLinens) > 1
                else None
            )
            first_line = errataLinens[0] if errataLinens else ""
            parse_line = strip_veto_set_prefix(first_line) if not errata_id else first_line
            dbname, card_author = parseCardNameAndAuthor(parse_line)
            card_author = card_author.strip()
            # Resolve display name from card id (errata messages use id on first line)
            errata_card = await getExactCard(errata_id) if errata_id else None
            resolvedName = (
                errata_card.name if errata_card else (dbname or "Crazy card with no name")
            )
            resolvedAuthor = card_author if card_author != "" else "no author"
            cardMessage = f"**{resolvedName}** by **{resolvedAuthor}**"

            acceptedCards.append(cardMessage)

            if errata_card:
                set_to_add_to = errata_card.set
                channel_to_add_to = card_list_channel_for_set(errata_card.set)
            else:
                set_to_add_to, channel_to_add_to = compile_targets_for_veto_content(
                    acceptanceMessage
                )

            poll_thread = cast(
                Thread | None,
                guild.get_channel_or_thread(messageEntry.id),
            )
            existing_hcid = None
            if poll_thread:
                existing_hcid = await hcid_from_veto_poll_thread(poll_thread)

            await accept_card(
                bot=self.bot,
                file=file,
                cardMessage=cardMessage,
                cardName=resolvedName,
                authorName=card_author,
                message_set_id=set_to_add_to,
                channelIdForCard=channel_to_add_to,
                errata=errata_id is not None,
                errataId=errata_id,
                skip_reddit=skip_reddit,
                deferred_reddit_dir=deferred_reddit_dir,
                existing_hcid=existing_hcid,
            )

            await messageEntry.add_reaction(hc_constants.ACCEPT)
            thread = cast(Thread, guild.get_channel_or_thread(messageEntry.id))
            if thread:
                await thread.edit(archived=True)

        for messageEntry in vetoCardMessages:
            file = await attachment_to_file_with_retry(messageEntry.attachments[0])

            print(f"cvV processing {messageEntry.content}")

            acceptanceMessage = messageEntry.content
            dbname, card_author = parseCardNameAndAuthor(
                strip_veto_set_prefix(acceptanceMessage.splitlines()[0])
                if acceptanceMessage
                else acceptanceMessage
            )
            resolvedName = dbname if dbname != "" else "Crazy card with no name"
            resolvedAuthor = card_author if card_author != "" else "no author"
            cardMessage = f"**{resolvedName}** by **{resolvedAuthor}**"
            set_to_add_to, _channel_to_add_to = compile_targets_for_veto_content(acceptanceMessage)

            vetoedCards.append(get_card_message(messageEntry.content))

            existing_hcid = None
            poll_thread = cast(
                Thread | None,
                guild.get_channel_or_thread(messageEntry.id),
            )
            if poll_thread:
                existing_hcid = await hcid_from_veto_poll_thread(poll_thread)

            await accept_card(
                bot=self.bot,
                file=file,
                cardMessage=cardMessage,
                cardName=dbname,
                channelIdForCard=hc_constants.VETO_CARD_LIST,
                authorName=card_author,
                message_set_id=set_to_add_to,
                wasVetoed=True,
                skip_reddit=skip_reddit,
                deferred_reddit_dir=deferred_reddit_dir,
                existing_hcid=existing_hcid,
            )

            await messageEntry.add_reaction(hc_constants.ACCEPT)  # see ./README.md

        needsErrataCards: list[str] = []

        for messageEntry in errataCardMessages:
            print(f"cvE processing {messageEntry.content}")

            thread = guild.get_channel_or_thread(messageEntry.id)
            needsErrataCards.append(get_card_message(messageEntry.content))
            if thread:
                await cast(Thread, thread).edit(archived=True)

        for messageEntry in purgatoryCardMessages:
            print(f"cvP processing {messageEntry.content}")
            try:
                messageAge = timeNow - messageEntry.created_at
                if messageAge > timedelta(days=6):
                    thread = cast(Thread, guild.get_channel_or_thread(messageEntry.id))

                    if thread:
                        print(f"cvP thread found: {thread.id}")
                        threadMessages = [
                            tm async for tm in thread.history(oldest_first=True, limit=10)
                        ]
                        hellpit_target = parse_hellpit_thread_id_from_veto_poll_messages(
                            [tm.content for tm in threadMessages]
                        )
                        if hellpit_target is None:
                            raise ValueError("no hellpit jump URL in veto-poll thread")
                        hellpit_thread = cast(Thread, guild.get_channel_or_thread(hellpit_target))
                        newest_message = await anext(hellpit_thread.history(limit=1))
                        threadMessageAge = timeNow - newest_message.created_at

                        # then it was recently acted upon
                        recentlyNotified = threadMessageAge < timedelta(days=1)
                        if not recentlyNotified:
                            veto_council_to_notify = hc_constants.VETO_COUNCIL

                            role = cast(Role, get(guild.roles, id=veto_council_to_notify))

                            await thread.send(role.mention)

                        vetoHellCards.append(get_card_message(messageEntry.content))
                    else:
                        mysteryVetoHellCards.append(get_card_message(messageEntry.content))
            except Exception as e:
                print(f"ERROR: unable to process: {messageEntry.content} due to: {e}")

        veto_announcement_channel = getVetoHellpitsChannel(self.bot)

        await veto_announcement_channel.send(content="!! VETO POLLS HAVE BEEN PROCESSED !!")

        if len(acceptedCards) > 0:
            accepted_body = "\n".join(acceptedCards)
            accepted_message = f"||\u200b||\nACCEPTED CARDS: \n{accepted_body}"
            for i in range(0, len(accepted_message), hc_constants.LITERALLY_1984):
                await veto_announcement_channel.send(
                    content=accepted_message[i : i + hc_constants.LITERALLY_1984]
                )

        if len(needsErrataCards) > 0:
            errata_body = "\n".join(needsErrataCards)
            errataMessage = f"||\u200b||\nNEEDS ERRATA: \n{errata_body}"
            for i in range(0, len(errataMessage), hc_constants.LITERALLY_1984):
                await veto_announcement_channel.send(
                    content=errataMessage[i : i + hc_constants.LITERALLY_1984]
                )

        if len(vetoedCards) > 0:
            veto_body = "\n".join(vetoedCards)
            vetoMessage = f"||\u200b||\nVETOED: \n{veto_body}"
            for i in range(0, len(vetoMessage), hc_constants.LITERALLY_1984):
                await veto_announcement_channel.send(
                    content=vetoMessage[i : i + hc_constants.LITERALLY_1984]
                )

        if len(vetoHellCards) > 0:
            hell_body = "\n".join(vetoHellCards)
            hellMessage = f"||\u200b||\nVETO HELL: \n{hell_body}"
            for i in range(0, len(hellMessage), hc_constants.LITERALLY_1984):
                await veto_announcement_channel.send(
                    content=hellMessage[i : i + hc_constants.LITERALLY_1984]
                )
        if len(mysteryVetoHellCards) > 0:
            mystery_body = "\n".join(mysteryVetoHellCards)
            mysteryHellMessage = f"||\u200b||\nMYSTERY VETO HELL (Veto hell but the bot can't see the thread for some reason): \n{mystery_body}"
            for i in range(0, len(mysteryHellMessage), hc_constants.LITERALLY_1984):
                await veto_announcement_channel.send(
                    content=mysteryHellMessage[i : i + hc_constants.LITERALLY_1984]
                )

    @commands.command(aliases=["instanterrata"])
    async def instaerrata(self, ctx: commands.Context, *, incomingMessage: str = ""):
        """
        Cardname by Author
        Errata: <card id>
        """
        splitLines = incomingMessage.splitlines()
        cardMessage = splitLines[0]
        errataId = splitLines[1] if len(splitLines) > 1 else None
        if not can_instaerrata(cast(Member, ctx.author)):
            await ctx.send("You don't have permission to use that command.")
            return

        if not ctx.message.attachments:
            await ctx.send("Please attach an image file.")
            return

        if not errataId:
            await ctx.send(
                """please include the errata id in the format:
                           Cardname by Author
                           Errata: <card id>"""
            )
            return

        file = ctx.message.attachments[0]

        oversized_msg = oversized_card_image_message(ctx.author.id, file.size)
        if oversized_msg:
            await ctx.send(oversized_msg)
            return

        if not file.content_type or not file.content_type.startswith("image/"):
            await ctx.send("The attached file must be an image.")
            return

        if (len(cardMessage)) == 0 or " by " not in cardMessage:
            await ctx.send("Please attach a card message (Cardname by Author).")
            return
        elif cardMessage[0:3] == "by ":
            await ctx.send("Please include a card ID on the first line.")
            return
        else:
            dbname, card_author = parseCardNameAndAuthor(cardMessage)

        errata_id_clean = errataId.removeprefix("Errata: ").strip()
        db_card = await getExactCard(errata_id_clean)

        if not db_card:
            await ctx.send("Card not found")
            return
        set_id = db_card.set
        list_channel = card_list_channel_for_set(set_id)

        await accept_card(
            bot=self.bot,
            file=await attachment_to_file_with_retry(file),
            cardMessage=cardMessage,
            cardName=dbname,
            authorName=card_author,
            message_set_id=set_id,
            channelIdForCard=list_channel,
            errata=True,
            errataId=errata_id_clean,
        )

    @commands.command(name="join_card_thread", aliases=["jct"])
    async def join_card_thread(self, ctx: commands.Context, *, search_phrase: str):
        """
        Join a card thread fromveto-polls-hellpit by searching for phrase in thread name
        Usage: !jct thread-phrase
        """

        async def join_thread_logic(ctx: commands.Context, thread: Thread):
            """Helper to join a thread with proper checks"""
            try:
                await thread.add_user(ctx.author)
                await ctx.send(
                    f"✅ Added you to **{thread.name}**!\n{thread.mention}",
                    delete_after=15,
                )
            except Exception:
                traceback.print_exc()

        guild = ctx.guild
        if guild is None:
            await ctx.send("❌ This command only works in a server.", delete_after=10)
            return

        author = ctx.author
        if not isinstance(author, Member):
            await ctx.send("❌ This command only works in a server.", delete_after=10)
            return

        REQUIRED_ROLE_ID = hc_constants.SKELETONS

        required_role = guild.get_role(REQUIRED_ROLE_ID)

        if required_role not in author.roles:
            await ctx.send("❌ You don't have access to this command!", delete_after=10)
            return

        target_channel = guild.get_channel(hc_constants.VETO_HELLPITS)
        if not isinstance(target_channel, TextChannel):
            await ctx.send("❌ Target channel is unavailable.", delete_after=10)
            return

        # Get active threads (last 7 days)
        threads = target_channel.threads

        # Search for threads containing the phrase
        matching_threads = []
        for thread in threads:
            if thread.is_private() and search_phrase.lower() in thread.name.lower():
                matching_threads.append(thread)

        # If only one match, join it
        if len(matching_threads) == 1:
            thread = matching_threads[0]
            await join_thread_logic(ctx, thread)
            return

        try:
            # Sort by creation date (thread.id contains timestamp)
            matching_threads.sort(key=lambda x: x.id, reverse=True)  # Higher ID = newer

            # Automatically join the newest thread
            newest_thread = matching_threads[0]
            await join_thread_logic(ctx, newest_thread)
        except Exception:
            traceback.print_exc()


async def setup(bot: commands.Bot):
    await bot.add_cog(LifecycleCog(bot))


def _reset_countdowns_for_file(
    state_file: str,
    *,
    pause_on_closed_days: bool = False,
    cooldown_hours: float | None = None,
):
    if not os.path.exists(state_file):
        return
    limit = cooldown_hours if cooldown_hours is not None else hc_constants.SUBMISSION_COOLDOWN
    now = datetime.now(tz=UTC)
    lines_to_write = ""
    with open(state_file, "r") as file:
        lines = file.readlines()
        for line in lines:
            split_line = line.split("—")
            if len(split_line) > 1:
                tempDate = datetime.strptime(
                    line.split("—")[1].replace("\n", ""),
                    "%Y-%m-%dT%H:%M:%S%z",
                )

                if pause_on_closed_days:
                    timeSinceLast = elapsed_open_hours(tempDate, now)
                else:
                    timeSinceLast = (now - tempDate).total_seconds() / (60 * 60)

                if timeSinceLast <= limit:
                    lines_to_write += f"{line}"
    with open(state_file, "w") as file:
        file.write(lines_to_write)


def _reset_shared_submission_state_file():
    state_file = hc_constants.SUBMISSIONS_STATE_FILE
    if not os.path.exists(state_file):
        return
    now = datetime.now(tz=UTC)
    lines_to_write = ""
    with open(state_file, "r") as file:
        for line in file:
            split_line = line.split("—")
            if len(split_line) < 2:
                continue
            temp_date = datetime.strptime(
                split_line[1].replace("\n", ""),
                "%Y-%m-%dT%H:%M:%S%z",
            )
            if submission_cooldown_still_active(temp_date, now):
                lines_to_write += line
    with open(state_file, "w") as file:
        file.write(lines_to_write)


def reset_countdowns():
    print("reset")
    _reset_shared_submission_state_file()
    _reset_countdowns_for_file(
        hc_constants.MASTERPIECE_STATE_FILE,
        pause_on_closed_days=True,
        cooldown_hours=float(hc_constants.SUBMISSION_COOLDOWN),
    )
    print("end reset")


async def redditcatchup():

    pending = await count_pending_deferred_posts()
    if pending < 1:
        return
    print("Posting up to 1 deferred Reddit submissions")

    posted, errors = await process_deferred_reddit_posts(1)
    message = f"Posted {posted} to Reddit."
    if errors:
        message += f" {len(errors)} failed: " + "; ".join(errors[:5])
        if len(errors) > 5:
            message += f" (and {len(errors) - 5} more)"
    print(f"catchup complete {message}")
