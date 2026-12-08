ShopEase E-Commerce Application

1. Extract the ecommerce folder to Desktop.
2. Open CMD and run:
   cd %USERPROFILE%\Desktop\ecommerce
   py -m venv venv
   venv\Scripts\activate
   python -m pip install -r requirements.txt
   python app.py
3. Open http://127.0.0.1:5000 in your browser.
4. To create the first admin account, stop the server with Ctrl+C and run:
   python app.py create-admin
   Follow the prompts, then run python app.py again.

The database and secret.key are created automatically.
