import asyncio
import random
from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import text
from faker import Faker
from bson.objectid import ObjectId

# Add the parent directory to sys.path so we can import 'app'
import sys
sys.path.append("/app")

from app.core.database import AsyncSessionLocal
from app.core.mongo import (
    init_mongo, close_mongo, get_activities_collection,
    get_membership_collection, get_chat_messages_collection,
    get_notifications_collection, get_reports_collection
)
from app.models.user import User, UserRole
from app.models.tags import Tag
from app.models.notification_preferences import NotificationPreferences
from app.core.security import hash_password

fake = Faker()

async def seed_data():
    print("Initializing MongoDB...")
    await init_mongo()
    
    print("Connecting to PostgreSQL...")
    async with AsyncSessionLocal() as db:
        print("Clearing PostgreSQL data...")
        await db.execute(text("TRUNCATE TABLE notification_preferences, user_tags, tags, users RESTART IDENTITY CASCADE"))
        await db.commit()
        
        print("Creating tags...")
        tag_names = set()
        while len(tag_names) < 50:
            tag_names.add(fake.word())
        
        db_tags = []
        for name in tag_names:
            slug = name.lower().replace(" ", "-")
            tag = Tag(name=name.capitalize(), slug=slug, usage_count=0)
            db.add(tag)
            db_tags.append(tag)
        await db.commit()
        for tag in db_tags:
            await db.refresh(tag)
            
        print("Creating users...")
        
        # We need a predictable password for all to easily log in
        raw_password = "Password123!"
        hashed_pw = hash_password(raw_password)
        
        moderator = User(
            email="moderator@hangout.com",
            username="moderator_hero",
            password=hashed_pw,
            user_role=UserRole.moderator,
            is_active=True,
            bio=fake.sentence(),
            created_activities_count=0,
            visited_activities_count=0,
        )
        db.add(moderator)
        
        users = [moderator]
        for i in range(1, 75):
            u = User(
                email=f"user{i}@hangout.com",
                username=fake.unique.user_name()[:40] + f"_{i}",
                password=hashed_pw,
                is_active=True,
                bio=fake.text(max_nb_chars=200),
                created_activities_count=0,
                visited_activities_count=0,
            )
            db.add(u)
            users.append(u)
            
        await db.commit()
        
        for u in users:
            await db.refresh(u)
            
            # Create notification preferences
            prefs = NotificationPreferences(user_id=u.id)
            db.add(prefs)
            
            # Assign 2-5 random tags to user
            u_tags = random.sample(db_tags, random.randint(2, 5))
            u.favorite_tags.extend(u_tags)
            
        await db.commit()
        
        # Keep track of user intervals to prevent overlapping
        # user_id -> list of tuples (start_date, end_date)
        user_schedules = {u.id: [] for u in users}
        
        def is_overlapping(user_id, start_date, end_date):
            for existing_start, existing_end in user_schedules[user_id]:
                if max(start_date, existing_start) < min(end_date, existing_end):
                    return True
            return False

        print("Clearing MongoDB collections...")
        activities_col = await get_activities_collection()
        membership_col = await get_membership_collection()
        chat_col = await get_chat_messages_collection()
        notifications_col = await get_notifications_collection()
        reports_col = await get_reports_collection()
        
        await activities_col.delete_many({})
        await membership_col.delete_many({})
        await chat_col.delete_many({})
        await notifications_col.delete_many({})
        await reports_col.delete_many({})
        
        now = datetime.now(timezone.utc)
        
        print("Creating activities...")
        activity_docs = []
        
        def get_dates(status):
            base = now - timedelta(days=random.randint(-10, 10))
            if status == "active":
                # Must be in the future
                start = now + timedelta(days=random.randint(1, 7), hours=random.randint(1, 10))
                return now - timedelta(days=1), start, start + timedelta(hours=2), None, None, None
            elif status == "started":
                # Started recently, ends soon
                start = now - timedelta(hours=random.randint(1, 3))
                return start - timedelta(days=1), start, start + timedelta(hours=4), start, None, None
            elif status == "ended":
                # Ended recently
                start = now - timedelta(days=random.randint(1, 5))
                return start - timedelta(days=2), start, start + timedelta(hours=2), start, start + timedelta(hours=2), None
            elif status == "archived":
                # Ended long ago
                start = now - timedelta(days=random.randint(10, 30))
                end = start + timedelta(hours=3)
                return start - timedelta(days=5), start, end, start, end, end + timedelta(days=1)
            elif status == "canceled":
                # Could be in future or past
                start = now + timedelta(days=random.randint(-5, 5))
                return start - timedelta(days=5), start, start + timedelta(hours=2), None, None, start - timedelta(days=1)
        
        categories = ["games", "sport", "board_games", "movies", "foods", "music", "anime"]
        
        activities_data = [] # Store to use for relationships
        
        for i in range(1, 151):
            status = random.choices(
                ["active", "started", "ended", "archived", "canceled"],
                weights=[30, 10, 30, 20, 10], k=1
            )[0]
            created_at, date, end_date, started_at, ended_at, archived_at = get_dates(status)
            
            category = random.choice(categories)
            
            # Find a creator whose schedule doesn't overlap if it's not canceled
            creator = None
            available_users = list(users)
            random.shuffle(available_users)
            for u in available_users:
                if status == "canceled" or not is_overlapping(u.id, date, end_date):
                    creator = u
                    break
            
            if not creator:
                # Fallback, just pick random and ignore overlap (rare)
                creator = random.choice(users)
            
            if status != "canceled":
                user_schedules[creator.id].append((date, end_date))
                creator.created_activities_count += 1
            
            extra_data = None
            if category == "games":
                extra_data = {"category": "games", "game_name": fake.word().capitalize(), "platform": random.choice(["pc", "playstation", "xbox"]), "cover_status": "pending"}
            elif category == "movies":
                extra_data = {"category": "movies", "movie_name": fake.catch_phrase(), "genre": "Action"}
            elif category == "sport":
                extra_data = {"category": "sport", "sport_type": random.choice(["Football", "Basketball", "Tennis"]), "skill_level": "intermediate"}
            elif category == "board_games":
                extra_data = {"category": "board_games", "game_name": fake.word().capitalize(), "complexity": "medium"}
            elif category == "music":
                extra_data = {"category": "music", "genre": "Rock", "role": "listener"}
            elif category == "anime":
                extra_data = {"category": "anime", "anime_name": fake.word().capitalize(), "episode_range": "1-12"}
            
            activity_type = random.choice(["open", "closed"])
            activity_format = random.choice(["online", "offline"])
            
            doc_id = ObjectId()
            
            # 1 to 5 tags
            act_tags = [t.slug for t in random.sample(db_tags, random.randint(1, 5))]
            for t in db_tags:
                if t.slug in act_tags:
                    t.usage_count += 1
            
            doc = {
                "_id": doc_id,
                "title": fake.sentence(nb_words=4).replace(".", ""),
                "description": fake.text(max_nb_chars=300),
                "type": activity_type,
                "format": activity_format,
                "category": category,
                "extra_data": extra_data,
                "date": date,
                "end_date": end_date,
                "max_members": random.randint(5, 20),
                "current_members": 1,
                "creator_id": creator.id,
                "status": status,
                "tags": act_tags,
                "created_at": created_at,
                "updated_at": created_at,
            }
            if activity_format == "offline":
                doc["location"] = fake.address()
            if started_at: doc["started_at"] = started_at
            if ended_at: doc["ended_at"] = ended_at
            if archived_at: doc["archived_at"] = archived_at
            if status == "canceled": doc["canceled_at"] = created_at + timedelta(hours=1)
            
            activity_docs.append(doc)
            activities_data.append({"doc": doc, "creator": creator})
        
        await db.commit() # Save tag usage counts
        
        await activities_col.insert_many(activity_docs)
        
        print("Creating memberships & chats...")
        memberships = []
        chats = []
        
        for idx, item in enumerate(activities_data):
            act = item["doc"]
            creator = item["creator"]
            act_id = act["_id"]
            
            # Creator membership
            memberships.append({
                "activity_id": act_id, "user_id": creator.id, "status": "approved", 
                "role": "creator", "joined_at": act["created_at"],
                "attended_at": act.get("ended_at") if act["status"] in ["ended", "archived"] else None
            })
            if act["status"] in ["ended", "archived"]:
                creator.visited_activities_count += 1
            
            members_count = random.randint(2, act["max_members"] - 1)
            
            possible_members = [u for u in users if u.id != creator.id]
            random.shuffle(possible_members)
            
            added_members = 0
            approved_users = []
            
            for m in possible_members:
                if added_members >= members_count:
                    break
                    
                # Check overlap for this user
                if act["status"] != "canceled" and is_overlapping(m.id, act["date"], act["end_date"]):
                    continue
                
                status = "approved" if act["type"] == "open" else random.choices(["approved", "pending", "rejected"], weights=[60, 30, 10], k=1)[0]
                
                mem_doc = {
                    "activity_id": act_id, "user_id": m.id, "status": status, "role": "member", 
                    "joined_at": act["created_at"] + timedelta(minutes=random.randint(1, 60))
                }
                
                if status == "approved":
                    act["current_members"] += 1
                    approved_users.append(m)
                    if act["status"] != "canceled":
                        user_schedules[m.id].append((act["date"], act["end_date"]))
                    
                    if act["status"] in ["ended", "archived"]:
                        mem_doc["attended_at"] = act.get("ended_at")
                        m.visited_activities_count += 1
                
                memberships.append(mem_doc)
                added_members += 1
            
            # Update current_members in Mongo (we'll bulk update later)
            
            # Chat histories
            if act["status"] in ["active", "started", "ended", "archived"] and approved_users:
                chat_participants = [creator] + approved_users
                num_messages = random.randint(5, 30)
                msg_time = act["created_at"] + timedelta(minutes=5)
                
                chats.append({
                    "activity_id": act_id, "user_id": creator.id, 
                    "content": fake.sentence(), "message_type": "text", 
                    "created_at": msg_time, "username": creator.username
                })
                
                for _ in range(num_messages):
                    msg_time += timedelta(minutes=random.randint(1, 30))
                    speaker = random.choice(chat_participants)
                    chats.append({
                        "activity_id": act_id, "user_id": speaker.id, 
                        "content": fake.sentence(), "message_type": "text", 
                        "created_at": msg_time, "username": speaker.username
                    })
        
        await db.commit() # Save updated visited_activities_count and created_activities_count
        
        await membership_col.insert_many(memberships)
        if chats:
            await chat_col.insert_many(chats)
            
        # Bulk update current_members
        from pymongo import UpdateOne
        operations = [
            UpdateOne({"_id": item["doc"]["_id"]}, {"$set": {"current_members": item["doc"]["current_members"]}})
            for item in activities_data
        ]
        await activities_col.bulk_write(operations)
        
        print("Creating notifications...")
        notifs = []
        for u in users:
            for _ in range(random.randint(2, 8)):
                notifs.append({
                    "user_id": u.id, 
                    "type": random.choice(["membership_approved", "activity_reminder", "system", "tag_match"]), 
                    "title": fake.sentence(nb_words=3), 
                    "body": fake.sentence(), 
                    "priority": "normal", "channel": "web",
                    "created_at": now - timedelta(hours=random.randint(1, 48)), 
                    "expires_at": now + timedelta(days=7),
                    "data": {}
                })
                if random.choice([True, False]):
                    notifs[-1]["read_at"] = now - timedelta(minutes=random.randint(1, 60))
        await notifications_col.insert_many(notifs)
        
        print("Creating reports...")
        reports = []
        for _ in range(30):
            reporter = random.choice(users)
            reported = random.choice([u for u in users if u.id != reporter.id])
            status = random.choice(["open", "in_review", "resolved", "dismissed"])
            rep_doc = {
                "reporter_id": reporter.id, 
                "reported_user_id": reported.id, 
                "reason": fake.sentence(), 
                "status": status, 
                "created_at": now - timedelta(days=random.randint(1, 10)), 
                "updated_at": now - timedelta(days=1)
            }
            if status in ["in_review", "resolved", "dismissed"]:
                rep_doc["moderator_id"] = moderator.id
                rep_doc["taken_at"] = rep_doc["created_at"] + timedelta(hours=1)
            if status in ["resolved", "dismissed"]:
                rep_doc["resolved_at"] = rep_doc["taken_at"] + timedelta(hours=2)
                rep_doc["resolution"] = fake.sentence()
            
            reports.append(rep_doc)
        await reports_col.insert_many(reports)
        
        print(f"\n==========================================")
        print(f"Data seeded successfully!")
        print(f"Users created: {len(users)}")
        print(f"Activities created: {len(activity_docs)}")
        print(f"Chats created: {len(chats)}")
        print(f"==========================================")
        print(f"CREDENTIALS:")
        print(f"Moderator: moderator@hangout.com / {raw_password}")
        print(f"Regular User: user1@hangout.com / {raw_password}")
        print(f"==========================================\n")

    await close_mongo()

if __name__ == "__main__":
    asyncio.run(seed_data())
