#!/usr/bin/env python3
"""WA B2B checkout UI, independent of production payment and fiscalization.
Preview uses read-only local FURS registry. No external API or email transmission.
"""
import argparse
import os
from dataclasses import dataclass
import re
from typing import Optional

# Deliberately separate from admin keyboard and any persisted customer information.
MAX_EMAIL=254

def valid_email(value):
    if not isinstance(value,str) or not 3<=len(value)<=MAX_EMAIL or not value.isascii():
        return False
    if value.count('@')!=1:
        return False
    local,domain=value.split('@')
    if not 1<=len(local)<=64 or local.startswith('.') or local.endswith('.') or '..' in local:
        return False
    if not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_+-]+",local):
        return False
    labels=domain.split('.')
    if len(labels)<2 or not re.fullmatch(r'[A-Za-z]{2,63}|xn--[A-Za-z0-9-]{2,59}',labels[-1]):
        return False
    return all(re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?',x) for x in labels)

@dataclass(frozen=True)
class Buyer:
    tax_number:str
    name:str
    address:str
    registration_number:str
    email:Optional[str]

class Session:
    def __init__(self):
        self.reset()
    def reset(self):
        self.phase='choice'
        self.tax=''
        self.company=None
        self.email=''
        self.upper=False
        self.symbols=False
        self.done=False
    def select_business(self):
        self.reset()
        self.phase='tax'
    def select_company(self, row):
        if self.phase!='tax' or row.get('tax_number')!=self.tax:
            raise ValueError('Wrong company or session')
        name=str(row.get('name') or '').strip()
        address=str(row.get('address') or '').strip()
        if not name or not address:
            raise ValueError('Incomplete company')
        self.company=(self.tax,name,address,str(row.get('registration_number') or ''))
        self.email=''
        self.phase='company'
    def to_email(self):
        if self.phase!='company' or not self.company:
            raise ValueError('No confirmed company')
        self.phase='email'
    def edit_tax(self):
        self.phase='tax'
        self.company=None
        self.email=''
    def add_tax(self,key):
        if self.phase!='tax': return
        if key=='back': self.tax=self.tax[:-1]
        elif key=='clear': self.tax=''
        elif key in '0123456789' and len(key)==1 and len(self.tax)<8: self.tax+=key
    def add_email(self,key):
        if self.phase!='email': return
        if key=='back': self.email=self.email[:-1]
        elif key=='clear': self.email=''
        elif key=='shift': self.upper=not self.upper
        elif key=='symbols': self.symbols=not self.symbols
        elif key.isascii() and len(self.email)+len(key)<=MAX_EMAIL:
            self.email+=key
    def finish(self, private=False, no_email=False):
        if self.done: raise ValueError('Session already finished')
        if private:
            if self.phase!='choice': raise ValueError('Not private choice')
            buyer=None
        else:
            if self.phase!='review' or not self.company:
                raise ValueError('Company and email confirmation required')
            if not no_email and not valid_email(self.email): raise ValueError('Invalid email')
            buyer=Buyer(*self.company,None if no_email else self.email)
        self.reset()
        self.done=True
        return buyer

# Keys in a fixed order; separate strings for each existing kiosk language.
KEYS=('title','question','private','business','tax','find','back','clear','not_found',
      'unavailable','company','next','change','email','email_help','skip','review',
      'confirm','invalid_email','invalid_tax','cancel','choose','no_email','preview',
      'finished','restart','exit','expired','edit_email','shift','symbols')
WORDS={
'si':('Nakup na podjetje','Želite račun na podjetje?','NE - običajen nakup','DA - nakup na podjetje',
      'Vnesite davčno številko','POIŠČI PODJETJE','Nazaj','Počisti','Podjetje ni najdeno. Preverite številko.',
      'Iskanje trenutno ni na voljo. Poskusite pozneje.','Preverite podatke podjetja','Naprej','Spremeni številko',
      'E-pošta za račun','Vnesite naslov za prejem računa v PDF obliki.','Brez e-pošte','Potrdite podatke',
      'POTRDI IN PLAČAJ','Preverite obliko e-poštnega naslova.','Vnesite 8-mestno davčno številko.','Prekliči',
      'Izberite podjetje','Brez e-pošte - samo tisk','PREDOGLED - brez plačila','Predogled končan',
      'Nov predogled','Zapri','Seja je potekla.','Spremeni e-pošto','Velike črke','Simboli'),
'en':('Business purchase','Do you need a business invoice?','NO - private purchase','YES - business purchase',
      'Enter the tax number','FIND COMPANY','Back','Clear','Company not found. Check the number.',
      'Lookup unavailable. Try again later.','Check company details','Next','Change number',
      'Invoice email','Enter the address for your PDF invoice.','No email','Confirm your details',
      'CONFIRM AND PAY','Check the email address format.','Enter an 8-digit tax number.','Cancel',
      'Choose company','No email - print only','PREVIEW - no payment','Preview completed',
      'New preview','Exit','Session expired.','Change email','Uppercase','Symbols'),
'hr':('Kupnja na tvrtku','Želite li račun na tvrtku?','NE - obična kupnja','DA - kupnja na tvrtku',
      'Unesite slovenski porezni broj','PRONAĐI TVRTKU','Natrag','Obriši','Tvrtka nije pronađena. Provjerite broj.',
      'Pretraživanje nije dostupno. Pokušajte kasnije.','Provjerite podatke tvrtke','Dalje','Promijeni broj',
      'E-pošta za račun','Unesite adresu za primitak PDF računa.','Bez e-pošte','Potvrdite podatke',
      'POTVRDI I PLATI','Provjerite format e-pošte.','Unesite 8-znamenkasti porezni broj.','Odustani',
      'Odaberite tvrtku','Bez e-pošte - samo ispis','PREGLED - bez plaćanja','Pregled završen',
      'Novi pregled','Zatvori','Sesija je istekla.','Promijeni e-poštu','Velika slova','Simboli'),
'de':('Firmenkauf','Benötigen Sie eine Firmenrechnung?','NEIN - Privatkauf','JA - Firmenkauf',
      'Slowenische Steuernummer eingeben','FIRMA SUCHEN','Zurück','Löschen','Firma nicht gefunden. Nummer prüfen.',
      'Suche nicht verfügbar. Später versuchen.','Firmendaten prüfen','Weiter','Nummer ändern',
      'E-Mail für Rechnung','Adresse für die PDF-Rechnung eingeben.','Ohne E-Mail','Daten bestätigen',
      'BESTÄTIGEN UND ZAHLEN','E-Mail-Format prüfen.','8-stellige Steuernummer eingeben.','Abbrechen',
      'Firma auswählen','Ohne E-Mail - nur Ausdruck','VORSCHAU - keine Zahlung','Vorschau beendet',
      'Neue Vorschau','Schließen','Sitzung abgelaufen.','E-Mail ändern','Großbuchstaben','Symbole')
}
TEXT={lang:dict(zip(KEYS,words)) for lang,words in WORDS.items()}

def build_ui(language,lookup,on_finish,on_cancel,preview=True,timeout=90,background_source=None,font_name=None):
    # Imports are intentionally lazy: --self-test does not open a display.
    from kivy.clock import Clock
    from kivy.uix.boxlayout import BoxLayout
    from kivy.uix.gridlayout import GridLayout
    from kivy.uix.scrollview import ScrollView
    from kivy.uix.button import Button
    from kivy.uix.label import Label
    from kivy.graphics import Color,Rectangle,RoundedRectangle,Line
    from kivy.metrics import dp,sp

    class UI(BoxLayout):
        def __init__(self):
            super().__init__(orientation='vertical',padding=dp(18),spacing=dp(9))
            self.lang=language if language in TEXT else 'si'
            self.session=Session()
            self.timer=None
            self.message=''
            self.matches=[]
            self.no_email=False
            self.closed=False
            with self.canvas.before:
                Color(.13,.22,.15,1)
                self.bg=Rectangle(pos=self.pos,size=self.size)
                self.bg_image=None
                self.shade=None
                if background_source and os.path.isfile(str(background_source)):
                    Color(1,1,1,1)
                    self.bg_image=Rectangle(source=str(background_source),pos=self.pos,size=self.size)
                    Color(.04,.08,.05,.64)
                    self.shade=Rectangle(pos=self.pos,size=self.size)
            self.bind(pos=self.background,size=self.background)
            self.render()
            self.touch_timer()
        def background(self,*_):
            self.bg.pos=self.pos
            self.bg.size=self.size
            for rect in (self.bg_image,self.shade):
                if rect is not None:
                    rect.pos=self.pos
                    rect.size=self.size
        def tr(self,key):
            return TEXT[self.lang][key]
        def touch_timer(self):
            if self.timer: self.timer.cancel()
            if not self.closed:
                self.timer=Clock.schedule_once(lambda dt:self.cancel(),timeout)
        def on_touch_down(self,touch):
            if self.collide_point(*touch.pos): self.touch_timer()
            return super().on_touch_down(touch)
        def label(self,text,size=22,height=None):
            w=Label(text=str(text),font_size=sp(size),color=(1,1,1,.96),
                    halign='center',valign='middle',markup=False)
            if font_name:
                w.font_name=font_name
            if height is not None:
                w.size_hint_y=None
                w.height=dp(height)
            w.bind(size=lambda x,v:setattr(x,'text_size',(max(1,v[0]-dp(10)),max(1,v[1]-dp(4)))))
            return w
        def button(self,text,fn,primary=False,height=None,key_style=False):
            w=Button(text=str(text),font_size=sp(22 if key_style else 21),
                     background_normal='',background_down='',background_color=(0,0,0,0),
                     color=(1,1,1,.96),halign='center',valign='middle',markup=False,bold=not key_style)
            if font_name:
                w.font_name=font_name
            normal=(.84,.84,.84,.30) if key_style else ((.20,.33,.23,.84) if primary else (.45,.40,.34,.84))
            pressed=(.96,.96,.96,.42) if key_style else ((.17,.29,.20,.98) if primary else (.37,.33,.28,.98))
            border=(1,1,1,.65) if key_style else (.84,.71,.36,.85)
            radius=dp(12 if key_style else 18)
            with w.canvas.before:
                c=Color(*normal)
                bg=RoundedRectangle(pos=w.pos,size=w.size,radius=[radius])
                Color(*border)
                edge=Line(rounded_rectangle=(*w.pos,*w.size,radius),width=dp(1.3))
            def layout(*_):
                bg.pos=w.pos
                bg.size=w.size
                edge.rounded_rectangle=(*w.pos,*w.size,radius)
            w.bind(pos=layout,size=layout,state=lambda obj,state:setattr(c,'rgba',pressed if state=='down' else normal))
            w.bind(size=lambda x,v:setattr(x,'text_size',(max(1,v[0]-dp(8)),max(1,v[1]-dp(4)))))
            if height is not None:
                w.size_hint_y=None
                w.height=dp(height)
            # Ignore a queued release from a widget removed by a screen transition.
            def invoke(*_):
                if not self.closed and w.parent is not None and w.get_root_window() is not None:
                    self.touch_timer()
                    fn()
            w.bind(on_release=invoke)
            return w
        def row(self,*buttons,height=62):
            line=BoxLayout(spacing=dp(8),size_hint_y=None,height=dp(height))
            for text,fn,primary in buttons:
                line.add_widget(self.button(text,fn,primary))
            self.add_widget(line)
        def title(self,key):
            self.add_widget(self.label(self.tr(key),30,60))
        def set_message(self,key):
            self.message=self.tr(key)
            self.render()
        def change_lang(self,lang):
            self.lang=lang
            self.message=''
            self.render()
        def start_business(self):
            self.session.select_business()
            self.matches=[]
            self.message=''
            self.render()
        def edit_tax(self):
            self.session.edit_tax()
            self.matches=[]
            self.message=''
            self.render()
        def tax_key(self,key):
            self.session.add_tax(key)
            self.matches=[]
            self.message=''
            self.tax_label.text=self.session.tax or '--------'
        def search(self):
            if not re.fullmatch(r'[1-9][0-9]{7}',self.session.tax):
                self.set_message('invalid_tax')
                return
            try:
                result=lookup(self.session.tax)
                self.matches=list(result.get('matches') or [])
            except Exception:
                self.matches=[]
                self.set_message('unavailable')
                return
            if not self.matches:
                self.set_message('not_found')
            elif len(self.matches)==1:
                self.choose(self.matches[0])
            else:
                self.message=''
                self.render()
        def choose(self,company):
            try: self.session.select_company(company)
            except ValueError:
                self.set_message('unavailable')
                return
            self.matches=[]
            self.message=''
            self.render()
        def to_email(self):
            self.session.to_email()
            self.message=''
            self.render()
        def email_key(self,key):
            self.session.add_email(key)
            self.message=''
            if key in ('shift','symbols'):
                self.render()
            else:
                self.email_label.text=self.session.email or 'racuni@podjetje.si'
                self.status_label.text=''
        def review(self,skip=False):
            if not skip and not valid_email(self.session.email):
                self.set_message('invalid_email')
                return
            self.no_email=skip
            if skip: self.session.email=''
            self.session.phase='review'
            self.message=''
            self.render()
        def edit_email(self):
            self.session.phase='email'
            self.message=''
            self.render()
        def back_company(self):
            self.session.phase='company'
            self.session.email=''
            self.message=''
            self.render()
        def dispose(self):
            if self.timer: self.timer.cancel()
            self.timer=None
            self.closed=True
            self.session.reset()
            self.matches=[]
            self.message=''
            self.clear_widgets()
        def complete(self,private=False):
            if self.closed: return
            try: buyer=self.session.finish(private=private,no_email=self.no_email)
            except ValueError:
                self.set_message('invalid_email')
                return
            self.dispose()
            on_finish(buyer)
        def cancel(self):
            if self.closed:return
            self.dispose()
            on_cancel()
        def render(self):
            if self.closed:return
            self.clear_widgets()
            if preview:
                self.add_widget(self.label(self.tr('preview'),17,28))
                self.row(*[(x.upper(),lambda x=x:self.change_lang(x),x==self.lang) for x in TEXT],height=38)
            phase=self.session.phase
            s=self.session
            if phase=='choice':
                self.title('question')
                self.add_widget(self.button(self.tr('private'),lambda:self.complete(True)))
                self.add_widget(self.button(self.tr('business'),self.start_business,True))
            elif phase=='tax':
                self.title('choose' if self.matches else 'tax')
                if self.matches:
                    scroll=ScrollView()
                    choices=GridLayout(cols=1,spacing=dp(6),size_hint_y=None)
                    choices.bind(minimum_height=choices.setter('height'))
                    for company in self.matches:
                        description=company.get('name','')+'\n'+company.get('address','')
                        choices.add_widget(self.button(description,lambda c=company:self.choose(c),True,95))
                    scroll.add_widget(choices)
                    self.add_widget(scroll)
                    self.row((self.tr('change'),self.edit_tax,False))
                else:
                    self.tax_label=self.label(s.tax or '--------',34,60)
                    self.add_widget(self.tax_label)
                    keypad=GridLayout(cols=3,spacing=dp(7))
                    for key in ('1','2','3','4','5','6','7','8','9','clear','0','back'):
                        text=self.tr('clear') if key=='clear' else '⌫' if key=='back' else key
                        keypad.add_widget(self.button(text,lambda k=key:self.tax_key(k),key_style=True))
                    self.add_widget(keypad)
                    self.add_widget(self.button(self.tr('find'),self.search,True,60))
            elif phase=='company':
                self.title('company')
                tax,name,address,reg=s.company
                self.add_widget(self.label(name+'\n\n'+address+'\n\n'+tax,27))
                self.row((self.tr('change'),self.edit_tax,False),(self.tr('next'),self.to_email,True))
            elif phase=='email':
                self.title('email')
                self.add_widget(self.label(self.tr('email_help'),18,34))
                self.email_label=self.label(s.email or 'racuni@podjetje.si',24,65)
                self.add_widget(self.email_label)
                keyboard=BoxLayout(orientation='vertical',spacing=dp(6))
                rows=['1234567890','qwertzuiop','asdfghjkl','yxcvbnm'] if not s.symbols else ['1234567890','!#$%&*+=?','^_-/.\'@','ABCDEFGHIJKLMNOPQRSTUVWXYZ'[:10]]
                if s.symbols: rows=['1234567890','!#$%&*+=?','^_-/.\'@']
                for keys in rows:
                    line=BoxLayout(spacing=dp(5))
                    for k in keys:
                        k=k.upper() if s.upper else k
                        line.add_widget(self.button(k,lambda k=k:self.email_key(k),key_style=True))
                    keyboard.add_widget(line)
                line=BoxLayout(spacing=dp(5))
                for k,caption in [('shift','⇧'),('symbols','ABC' if s.symbols else '#+='),
                                  ('@','@'),('.','.'),('-','-'),('_','_'),('+','+'),
                                  ('back','⌫'),('clear',self.tr('clear'))]:
                    line.add_widget(self.button(caption,lambda k=k:self.email_key(k),key_style=True))
                keyboard.add_widget(line)
                line=BoxLayout(spacing=dp(5))
                for k in ('.si','.com','.eu','gmail.com'):
                    line.add_widget(self.button(k,lambda k=k:self.email_key(k),key_style=True))
                keyboard.add_widget(line)
                self.add_widget(keyboard)
                self.row((self.tr('back'),self.back_company,False),(self.tr('skip'),lambda:self.review(True),False),
                         (self.tr('next'),self.review,True))
            elif phase=='review':
                self.title('review')
                tax,name,address,reg=s.company
                self.add_widget(self.label(name+'\n\n'+address+'\n'+tax+'\n\n'+(s.email if not self.no_email else self.tr('no_email')),24))
                self.row((self.tr('edit_email'),self.edit_email,False),(({'si':'POTRDI (TEST)','en':'CONFIRM (TEST)','de':'BESTÄTIGEN (TEST)','hr':'POTVRDI (TEST)'}[self.lang] if preview else self.tr('confirm')),self.complete,True))
            self.status_label=self.label(self.message,17,32)
            self.add_widget(self.status_label)
            self.row((self.tr('cancel'),self.cancel,False),height=48)
    return UI()

def self_test():
    assert all(len(words)==len(KEYS) for words in WORDS.values())
    for email in ('racuni@podjetje.si','A.B+test@sub.example.com','a_b@example.eu'):
        assert valid_email(email)
    for email in ('','a@b','a..b@example.com','a@-example.com','x@y.si\nBcc: other@y.si','@example.com','a b@x.si','č@x.si','a@x..si'):
        assert not valid_email(email)
    s=Session()
    assert s.finish(private=True) is None
    try:s.finish(private=True)
    except ValueError:pass
    else:raise AssertionError('duplicate finish')
    s.select_business()
    for k in '123456789':s.add_tax(k)
    assert s.tax=='12345678'
    try:s.select_company({'tax_number':'87654321','name':'Wrong','address':'Wrong'})
    except ValueError:pass
    else:raise AssertionError('wrong tax accepted')
    s.select_company({'tax_number':s.tax,'name':'Test d.o.o.','address':'Test 1','registration_number':'1'})
    s.to_email()
    for k in 'racuni@example.si':s.add_email(k)
    try:s.finish()
    except ValueError:pass
    else:raise AssertionError('review bypassed')
    s.phase='review'
    b=s.finish()
    assert b.email=='racuni@example.si' and s.email=='' and s.company is None
    s.select_business()
    s.tax='12345678'
    s.select_company({'tax_number':s.tax,'name':'Second','address':'Test 2'})
    s.to_email()
    s.phase='review'
    b=s.finish(no_email=True)
    assert b.email is None and b.name=='Second' and not s.tax
    print('PASS: translations, tax entry, wrong-company rejection, email validation, explicit review, optional email, duplicate finish, session isolation')

def preview(lang):
    os.environ['KIVY_NO_ARGS']='1'
    from kivy.config import Config
    Config.set('graphics','fullscreen','auto')
    Config.set('graphics','show_cursor','0')
    from kivy.app import App
    from kivy.uix.boxlayout import BoxLayout
    from kivy.uix.label import Label
    from kivy.uix.button import Button
    import wa_si_company_registry as registry
    class Preview(App):
        def build(self):
            self.title='WA B2B - PREVIEW ONLY'
            self.host=BoxLayout(orientation='vertical')
            self.new()
            return self.host
        def new(self,*_):
            self.host.clear_widgets()
            self.screen=build_ui(lang,lambda tax:registry.lookup(registry.DEFAULT_DB,tax),
                                 self.finished,self.cancelled,preview=True)
            self.host.add_widget(self.screen)
        def finished(self,buyer):
            # Do not log or persist customer details; only show a completion result.
            self.result(TEXT[lang]['finished']+' - '+('B2B' if buyer else 'B2C'))
        def cancelled(self):
            self.result(TEXT[lang]['expired']+' / '+TEXT[lang]['cancel'])
        def result(self,message):
            self.host.clear_widgets()
            self.host.add_widget(Label(text=message,font_size=30))
            for text,fn in [(TEXT[lang]['restart'],self.new),(TEXT[lang]['exit'],lambda *_:self.stop())]:
                b=Button(text=text,font_size=26,size_hint_y=.25)
                b.bind(on_release=fn)
                self.host.add_widget(b)
        def on_stop(self):
            if getattr(self,'screen',None):self.screen.dispose()
    Preview().run()

def main():
    p=argparse.ArgumentParser(description=__doc__)
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument('--self-test',action='store_true')
    g.add_argument('--preview',action='store_true')
    p.add_argument('--lang',choices=tuple(TEXT),default='si')
    a=p.parse_args()
    if a.self_test:self_test()
    else:preview(a.lang)

if __name__=='__main__':main()
