# python_dotenv
from dotenv import load_dotenv
import os

# ----------------------------------------------------------------------------------------------------------------------
#
# MAIN - To be used for tests only!
#
# ----------------------------------------------------------------------------------------------------------------------

if __name__ == "__main__":

    # Load the .env file
    load_dotenv()

    password = os.getenv("PASS")
    phone_number = os.getenv("NUMBER")
    email = os.getenv("EMAIL")

    stand_alone = False

    if stand_alone:

        from ho_mobile_account.ho_mobile import HoMobile

        ho_mobile = HoMobile(password)
        if phone_number:
            ho_mobile.get_phone_number_credit(phone_number)
        elif email:
            ho_mobile.get_email_credit(email)
        else:
            print("Please provide either a phone number or an email address.")

    else:

        from custom_components.ho_mobile.ho_mobile import HoMobile

        if phone_number:
            ho_mobile = HoMobile(params={
                'phone_number': phone_number,
                'password': password
            })
            import asyncio
            asyncio.run(ho_mobile.fetch_data())
            import time
            time.sleep(5)
            asyncio.run(ho_mobile.fetch_data())
        elif email:
            ho_mobile = HoMobile(params={
                'email': email,
                'password': password
            })
            import asyncio
            asyncio.run(ho_mobile.fetch_data())
            import time
            time.sleep(5)
            asyncio.run(ho_mobile.fetch_data())
        else:
            print("Please provide either a phone number or an email address.")
